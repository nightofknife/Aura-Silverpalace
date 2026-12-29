"""Background-only startup and normal exit of the PC client."""
from contextlib import contextmanager
from dataclasses import replace
from time import monotonic, time

import psutil
import win32con
import win32event
import win32gui

from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from .background_window import SilverCityWindow
from . import game_entry, game_exit, official_launcher

CLIENT = game_exit.CLIENT
HOST = "AuraHost.exe"
_CURRENT = object()


@contextmanager
def _exclusive():
    # The desktop worker and CLI have independent schedulers.
    lock = win32event.CreateMutex(None, False, r"Local\Aura.SilverCity.GameLifecycle")
    try:
        if win32event.WaitForSingleObject(lock, 0) not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise TargetRuntimeError("game_busy", "已有启动或关闭游戏任务正在运行。")
        try:
            yield current_operation_scope() or OperationScope()
        finally:
            win32event.ReleaseMutex(lock)
    finally:
        lock.Close()


def _only(name):
    matches = [p.pid for p in psutil.process_iter(["name"])
               if (p.info["name"] or "").casefold() == name.casefold()]
    if len(matches) > 1:
        if name == CLIENT:
            raise TargetRuntimeError("target_ambiguous", "检测到多个客户端，请只保留一个游戏客户端。")
        raise TargetRuntimeError("host_ambiguous", "请只保留一个常驻宿主。")
    try:
        if matches:
            proc = psutil.Process(matches[0])
            if proc.name().casefold() == name.casefold():
                return proc
    except psutil.NoSuchProcess:
        pass
    return None


def _window(config, client):
    # Pin all three selectors even if a local configuration was edited.
    target = replace(config.target, mode="process", pid=client.pid, process_name=CLIENT,
                     exe_path_contains="\\SilverPalace\\Binaries\\Win64\\", class_name="UnrealWindow",
                     class_exact=True, require_visible=True, allow_child_window=False)
    try:
        return SilverCityWindow.create(target)
    except TargetRuntimeError as exc:
        if exc.code not in ("window_not_found", "window_not_visible", "window_client_rect_invalid"):
            raise
        return None


def _check_host(host, client):
    if _only(HOST) != host or client is not None and host.create_time() >= client.create_time():
        raise TargetRuntimeError("host_changed", "宿主或启动顺序已变化。请先启动常驻宿主，再启动游戏。")


def _start_client(host, scope, deadline, progress):
    def can_launch():
        scope.checkpoint()
        _check_host(host, None)
        return _only(CLIENT) is None and monotonic() < deadline

    progress("launcher", "正在检查官方启动器。")
    launcher = official_launcher.open_launcher(can_launch)
    progress("launcher", "正在后台查找「开始游戏」。如有更新或登录提示，请先处理。")
    invoked = restarted = False
    waiting_since = waiting_on = None
    while monotonic() < deadline:
        scope.checkpoint()
        current = _only(CLIENT)
        _check_host(host, current)
        if current is not None:
            progress("window", f"已发现游戏进程 {current.pid}，正在等待游戏窗口。")
            return current, invoked
        if not invoked:
            invoked = launcher.invoke_start(can_launch)
            if invoked:
                progress("window", "已在后台请求「开始游戏」，正在等待游戏窗口。")
            elif not launcher.waiting:
                waiting_since = None
            elif waiting_since is None or waiting_on != launcher.prepared:
                progress("launcher", "启动器显示「等待中」，正在等待就绪。")
                waiting_since, waiting_on = monotonic(), launcher.prepared
            elif not restarted and monotonic()-waiting_since >= 30:
                stalled = launcher.close_stalled(can_launch)
                if stalled is not None:
                    restarted = True
                    progress("launcher", "启动器持续等待，正在后台重启一次。")
                    until = min(deadline, monotonic()+25)
                    while stalled.is_running() and monotonic() < until and can_launch():
                        scope.sleep(.3)
                    if can_launch():
                        if stalled.is_running():
                            raise TargetRuntimeError("launcher_busy", "原启动器未正常退出，未重复打开。")
                        launcher = official_launcher.open_launcher(can_launch)
                        waiting_since = None
        scope.sleep(.15 if invoked or launcher.prepared is None else .5)
    raise TargetRuntimeError("game_start_timeout", "等待客户端超时，请检查官方启动器。")


def start_game(config, *, host=None, expected=None, progress=lambda phase, message: None):
    with _exclusive() as scope:
        deadline = monotonic() + 300
        scope.checkpoint()
        host = host or _only(HOST)
        if host is None:
            raise TargetRuntimeError("host_missing", "请先启动配套的常驻宿主 AuraHost，再启动游戏。")
        client = _only(CLIENT)
        if expected is not None and client != expected:
            raise TargetRuntimeError("game_changed", "游戏实例已变化，请重新检查。")
        _check_host(host, client)

        invoked = False
        if client is None:
            client, invoked = _start_client(host, scope, deadline, progress)

        def check_client():
            scope.checkpoint()
            if monotonic() >= deadline:
                raise TargetRuntimeError("game_start_timeout", "等待大世界超时，请检查启动器和游戏状态。")
            if _only(CLIENT) != client:
                raise TargetRuntimeError("game_changed", "游戏在启动过程中退出或更换了实例，请检查客户端。")
            _check_host(host, client)

        check_client()
        while (window := _window(config, client)) is None:
            scope.sleep(.15)
            check_client()
        if invoked:
            check_client()
            official_launcher.background(window.hwnd, client.pid, opened=True)
            scope.sleep(.2)

        def check():
            check_client()
            window.ensure_alive()
            if window.is_foreground() or window.is_minimized():
                raise TargetRuntimeError("game_not_background", "请保持游戏在后台且未最小化，已停止操作。")

        with window.operation():
            game_entry.wait_for_world(client, host, scope, deadline, check, progress)
        return dict(pid=client.pid, reason="world_ready", message=f"角色已进入大世界  ·  PID {client.pid}")


def _close_client(config, client, scope, progress):
    window = _window(config, client)
    if window is not None:
        with window.operation():
            if _only(CLIENT) != client:
                raise TargetRuntimeError("game_changed", "游戏实例已变化，已取消关闭。")
            window.ensure_alive()
            if window.is_foreground():
                raise TargetRuntimeError("game_not_background", "游戏在前台，未发送退出请求。请先切回助手。")
            scope.checkpoint()
            win32gui.PostMessage(window.hwnd, win32con.WM_CLOSE, 0, 0)
        progress("exiting", "已请求游戏正常退出，正在等待客户端结束。")
    else:
        progress("exiting", "暂未找到游戏窗口，正在核对客户端是否已退出。")
    deadline = monotonic() + 30
    while client.is_running():
        if monotonic() >= deadline:
            if _only(CLIENT) != client or _window(config, client) is not None:
                raise TargetRuntimeError("game_close_timeout", "游戏仍在运行，请检查游戏窗口。未强制结束游戏。")
            scope.checkpoint()
            return game_exit.close_windowless_client(client)
        scope.sleep(0.25)
    return False


def close_game(config, *, expected=_CURRENT, progress=lambda phase, message: None):
    with _exclusive() as scope:
        started = time()
        scope.checkpoint()
        client = _only(CLIENT)
        if client is not None and expected is not _CURRENT and expected != client:
            raise TargetRuntimeError("game_changed", "游戏实例已变化，已取消关闭。")
        residual = client and _close_client(config, client, scope, progress)

        def check():
            scope.checkpoint()
            if _only(CLIENT) is not None:
                raise TargetRuntimeError("game_changed", "另一个游戏实例正在运行，已停止清理。")

        check()
        result = game_exit.close_launcher(scope, check, progress, started)
        if residual:
            result["cleaned"].append(CLIENT)
        message = "游戏和启动器已退出。" if result["checked"] else "游戏已退出，未找到官方启动器安装记录，未清理辅助进程。"
        if result["cleaned"]:
            message += f"已清理 {len(result['cleaned'])} 个残留进程。"
        changed = client or result["launcher_closed"] or result["cleaned"]
        return dict(pid=client.pid if client else None, reason="closed" if changed else "already_closed",
                    message=message, **result)
