"""Single public entry for the current fight. Never opens a stage or claims rewards."""
from __future__ import annotations

from contextlib import closing, nullcontext

import psutil
import win32api
import win32con

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from .....aura_base.src.platform.contracts import TargetRuntimeError
from ..public_host import PublicHost
from .defense import DefenseOptions
from .flash import WindowFlash
from .solo import SoloOptions


def _host_pid():
    # The named pipe's server PID is checked again by PublicHost on the same handle.
    pids = [p.pid for p in psutil.process_iter(["name"])
            if (p.info.get("name") or "").casefold() == "aurahost.exe"]
    if len(pids) != 1:
        raise TargetRuntimeError("combat_host_unavailable", "请先连接唯一的 AuraHost，或指定宿主 PID。")
    return pids[0]


def _check(target, binding):
    scope = current_operation_scope()
    if scope is not None:
        scope.checkpoint()
        control = scope.run_control
        if control is not None and (control.paused or control.epoch != scope.input_epoch):
            raise TargetRuntimeError("combat_interrupted", "战斗任务已暂停，停止本次输入。")
    target.ensure_available()
    if (target.binding.pid, target.binding.hwnd) != binding:
        raise TargetRuntimeError("combat_target_changed", "游戏窗口已改变。")
    if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
        raise TargetRuntimeError("combat_interrupted", "已按 Esc 停止战斗。")


def run_combat(target, options=None, *, duration_s=300, observe_only=False, log=None, log_path=None,
               check=None, resume_guide=None, host=None, host_pid=None, expected_epoch=None,
               expected_bridge_generation=None, flash_reader=None):
    """Run one fight using a borrowed public session or a single private connection.

    Pass SoloOptions for single-character combat or DefenseOptions for reactions only.
    A caller retaining a public session owns its lifetime. Failure never reconnects.
    """
    from .public_encounter import run_encounter

    if options is None:
        options = SoloOptions()
    if (not isinstance(options, (SoloOptions, DefenseOptions))
            or type(duration_s) is not int or not 1 <= duration_s <= 3600
            or type(observe_only) is not bool or check is not None and not callable(check)
            or host is not None and host_pid is not None):
        raise ValueError("Invalid combat options.")
    binding = target.binding.pid, target.binding.hwnd

    def guard():
        if check is not None and check() is False:
            raise TargetRuntimeError("combat_interrupted", "战斗已暂停。")
        _check(target, binding)

    with target.operation():
        guard()
        if host is None:
            owner = PublicHost(binding[0], _host_pid() if host_pid is None else host_pid)
        else:
            if host.game_pid != binding[0]:
                raise TargetRuntimeError("combat_target_changed", "公开宿主与战斗目标不一致。")
            owner = nullcontext(host)
        with owner as session:
            if not isinstance(session.info, dict):
                raise TargetRuntimeError("combat_host_unavailable", "请先打开并绑定战斗会话。")
            if (expected_bridge_generation is not None
                    and session.info.get("bridge_generation") != expected_bridge_generation):
                raise TargetRuntimeError("combat_target_changed", "战斗接管前桥接会话已改变。")
            # Share the recorder's feed when available. A dedicated reader
            # starts lazily only if an instance has supplemental hints.
            source = (closing(WindowFlash(target)) if flash_reader is None and options.adaptive_defense
                      else nullcontext(flash_reader))
            with source as read_flash:
                return run_encounter(session, guard=guard, expected_epoch=expected_epoch,
                                     timeout_s=duration_s, options=options, observe_only=observe_only,
                                     log=log, log_path=log_path, resume_guide=resume_guide, flash_reader=read_flash)


def run_defense(target, options: DefenseOptions, *, duration_s=90, **kwargs):
    if not isinstance(options, DefenseOptions):
        raise ValueError("Invalid defense options.")
    return run_combat(target, options, duration_s=duration_s, **kwargs)


def run_solo(target, options: SoloOptions, *, expected_generation=None, host=None, **kwargs):
    """Compatibility for existing callers whose generation predates the public epoch."""
    if not isinstance(options, SoloOptions):
        raise ValueError("Invalid single-character options.")
    if host is not None:
        from ..desktop_session import DesktopHost

        if isinstance(host, DesktopHost):
            # Legacy navigation pins the host identity only. All combat I/O is public.
            if expected_generation is None:
                expected_generation = host.identity.generation
            host.check(target.binding.pid, expected_generation)
            kwargs["host_pid"] = host.pid
            host = None
    if expected_generation is not None:
        key = "expected_epoch" if host is not None else "expected_bridge_generation"
        kwargs[key] = expected_generation
    return run_combat(target, options, host=host, **kwargs)
