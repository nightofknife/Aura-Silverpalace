"""Release the official launcher and its remaining user-mode helpers."""
from pathlib import Path
import re

import psutil
import win32con
import win32gui
import win32process

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import official_launcher


CLIENT = "SilverPalaceClient-Win64-Shipping.exe"
_LAUNCHERS = {"launcher.exe", "silverpalacelaunchercn.exe"}
_VERSIONED = {"silverpalacelaunchercn.exe", "silverpalacemonitorcn.exe", "epicwebhelper.exe"}
_GAME_FILES = {Path("Silver Palace/SilverPalaceClient.exe"),
               Path("Silver Palace/Engine/Binaries/Win64/EpicWebHelper.exe")}
_NAMES = _LAUNCHERS | _VERSIONED | {path.name.casefold() for path in _GAME_FILES}


def _known_image(root, image):
    """Never apply a basename-only termination rule, even to a child process."""
    if not image.is_relative_to(root):
        return False
    rel = image.relative_to(root)
    return (rel == Path("Launcher.exe") or rel in _GAME_FILES or
            len(rel.parts) == 2 and rel.name.casefold() in _VERSIONED
            and re.fullmatch(r"\d+(\.\d+){2,3}", rel.parts[0]) is not None)


def _candidates(root):
    found = {}
    for item in psutil.process_iter(["name"]):
        if (item.info["name"] or "").casefold() not in _NAMES:
            continue
        try:
            proc = psutil.Process(item.pid)
            image = Path(proc.exe()).resolve()
            if _known_image(root, image) and official_launcher._signed_by_publisher(image):
                found[proc] = image
        except psutil.NoSuchProcess:
            continue
    return found


def _windows(proc):
    # The Qt launcher keeps the main window hidden while in the tray.
    handles = []

    def collect(hwnd, _):
        if (win32process.GetWindowThreadProcessId(hwnd)[1] == proc.pid and not win32gui.GetParent(hwnd)
                and win32gui.GetWindowText(hwnd) == "白银之城" and win32gui.GetClassName(hwnd).startswith("Qt")):
            handles.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    return handles


def _stop_residual(proc, image):
    try:
        if not proc.is_running():
            return False
        if Path(proc.exe()).resolve() != image or not official_launcher._signed_by_publisher(image):
            raise TargetRuntimeError("game_changed", "残留进程身份无法确认，已停止清理。")
        foreground = win32gui.GetForegroundWindow()
        if foreground and win32process.GetWindowThreadProcessId(foreground)[1] == proc.pid:
            raise TargetRuntimeError("game_not_background", "目标仍在前台，未强制结束。")
        # psutil checks creation time before terminating this specific process.
        proc.terminate()
        proc.wait(3)
        return True
    except psutil.NoSuchProcess:
        return False
    except (psutil.AccessDenied, psutil.TimeoutExpired) as exc:
        raise TargetRuntimeError("game_cleanup_failed", f"未确认 {image.name} 已退出。") from exc


def close_windowless_client(client):
    image = Path(client.exe()).resolve()
    expected = official_launcher.locate().parent.resolve() / "Silver Palace/SilverPalace/Binaries/Win64" / CLIENT
    if image != expected or official_launcher._windows(client.pid):
        raise TargetRuntimeError("game_close_timeout", "无法确认无窗口的残留客户端，未强制结束。")
    return _stop_residual(client, image)


def close_launcher(scope, check, progress, started):
    try:
        root = official_launcher.locate().parent.resolve()
    except TargetRuntimeError as exc:
        if exc.code != "launcher_missing":
            raise
        return dict(launcher_closed=False, cleaned=[], checked=False)
    targets = _candidates(root)
    if any(proc.create_time() > started for proc in targets):
        raise TargetRuntimeError("game_cleanup_changed", "出现新的启动器或辅助进程，已停止清理。")
    launchers = [p for p, image in targets.items() if image.name.casefold() in _LAUNCHERS]
    if launchers:
        progress("launcher_exit", "正在退出官方启动器。")
    for proc in launchers:
        handles = _windows(proc)
        check()
        if len(handles) > 1:
            raise TargetRuntimeError("launcher_ambiguous", "启动器窗口不唯一，已停止清理。")
        if handles and proc.is_running():
            hwnd = handles[0]
            if win32gui.GetForegroundWindow() == hwnd:
                raise TargetRuntimeError("game_not_background", "启动器仍在前台，已停止清理。")
            if win32process.GetWindowThreadProcessId(hwnd)[1] == proc.pid:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)

    # Allow the Qt launcher and monitor to shut down in their normal order.
    for _ in range(60 if launchers else 8):
        if not any(p.is_running() for p in targets):
            break
        scope.sleep(.25)
    cleaned = []
    for proc, image in targets.items():
        if proc.is_running():
            progress("cleanup", f"正在清理残留进程 {image.name}。")
            check()
            if _stop_residual(proc, image):
                cleaned.append(image.name)
    check()
    if _candidates(root):
        raise TargetRuntimeError("game_cleanup_changed", "检测到新的启动器或辅助进程，未继续清理。")
    return dict(launcher_closed=bool(launchers), cleaned=cleaned, checked=True)
