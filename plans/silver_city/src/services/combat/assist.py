"""Continuous, tap-only defense for a player controlling the character."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from threading import Lock
from time import monotonic, sleep

import win32api
import win32con
import win32gui

from .....aura_base.src.platform.contracts import TargetRuntimeError
from ..public_host import PublicHost
from .controller import CombatController
from .defense import DefenseOptions
from .live import _check as check_target
from .observation import BASE, FULL, _decode, _finite, _observe
from .public_attack import enabled_taps, require_combat_actions, tap_action
from .public_encounter import _neutral


def options_for(args):
    if (not isinstance(args, dict) or args.keys() != {"auto_dodge", "auto_parry"}
            or any(type(v) is not bool for v in args.values())):
        raise ValueError("请分别指定自动闪避和自动弹反两个布尔开关。")
    return DefenseOptions(**args, auto_interrupt=False)


class AssistControl:
    """A single run's latest full settings. Never queue taps or replay a skipped decision."""
    def __init__(self):
        self._lock = Lock()
        self._revision = 0
        self._options = None

    def update(self, revision, args):
        with self._lock:
            if type(revision) is not int or revision <= 0:
                raise ValueError("实时辅助设置版本无效。")
            if revision > self._revision:
                self._options = options_for(args)
                self._revision = revision

    def snapshot(self, initial):
        with self._lock:
            return self._revision, self._options or initial

    def submit(self, host, revision, action, allowed, ready):
        # Serialize receipt and reconfiguration. Once an update is acknowledged,
        # no earlier tap can be in flight, even when a read overlapped the click.
        with self._lock:
            if (revision != self._revision or action not in ("parry", "dodge")
                    or action not in allowed or not ready()):
                return False
            try:
                tap_action(host, action)
            except TargetRuntimeError as exc:
                if exc.code != "public_host_rejected":
                    raise
                reason = exc.detail.get("reason")
                # No tap was admitted. Drop this decision and wait for new evidence.
                if reason == "CONTROL_BUSY":
                    return False
                if reason == "CONTROL_TAKEOVER" and host.info.get("schema_version") == "2026-12-29.33":
                    raise asyncio.CancelledError from exc
                message = ("宿主检测到手动接管，实时防御已停止。" if reason == "CONTROL_TAKEOVER"
                           else f"宿主拒绝实时防御动作（{reason or '未提供原因'}），已停止。")
                raise TargetRuntimeError(exc.code, message, exc.detail) from exc
            return True


def _manual_input(hwnd):
    # Movement and basic attacks can continue while the assistant defends.
    return win32gui.GetForegroundWindow() == hwnd and any(
        win32api.GetAsyncKeyState(key) & 0x8000 for key in (
            win32con.VK_RBUTTON, win32con.VK_LSHIFT,
            ord("E"), ord("Q"), win32con.VK_MENU))


MESSAGES = {
    "assist_idle": "两项都已关闭，当前只观察。",
    "assist_wait": "等待进入战斗，移动和镜头由你控制。",
    "assist_pause": "菜单或角色不可控，暂不出招。",
    "assist_conflict": "请关闭游戏内的进攻辅助和辅助化解，关闭后自动继续。",
    "battle": "战斗中，手动防御和技能优先。",
}


def _state(rows, allowed):
    scene, player = rows[:2]
    if not allowed:
        return "assist_idle"
    if (scene.get("paused") is True or player.get("cursor_visible") is True
            or player.get("player_controlled") is not True):
        return "assist_pause"
    if scene.get("in_combat") is not True:
        return "assist_wait"
    if scene.get("world_state") != 7:
        return "assist_pause"
    if len(rows) != len(FULL):
        return None
    gs = rows[5].get("game_state") or {}
    if gs.get("assist_attack") is True or gs.get("assist_defense") is True:
        return "assist_conflict"
    if gs.get("battle_active") is False or gs.get("paused") is True:
        return "assist_pause"
    return "battle"


def _check_resume(info, game_pid, host_pid, generation):
    if (type(generation) is not int or generation <= 0
            or info.get("schema_version") != "2026-12-29.33"
            or info.get("game_pid") != game_pid or info.get("host_pid") != host_pid
            or type(info.get("bridge_generation")) is not int or info["bridge_generation"] != generation
            or info.get("read_ready") is not True or info.get("write_ready") is not True
            or info.get("control_ready") is not True or not _neutral(info)):
        raise TargetRuntimeError("assist_session_changed", "宿主、游戏或桥接状态已变化或被占用，请重新检查连接。")


def _run(host, initial, control, guard, manual, notify, *, resume_generation=None):
    revision, controller, last_game = -1, None, None
    last_phase = ""
    counts = {"dodge": 0, "parry": 0}
    previous = None
    idle, stalled, pawn = False, None, None
    manual_until = 0.
    timeline = host.info.get("schema_version") in ("2026-12-28.32", "2026-12-29.33")

    def report(phase, message, **event):
        nonlocal last_phase
        if phase != last_phase or event:
            notify(phase=phase, message=message, revision=revision,
                   auto_dodge=options.auto_dodge, auto_parry=options.auto_parry, sent=counts.copy(), **event)
            last_phase = phase

    def wait_for_sample(now, delay):
        nonlocal stalled
        if stalled is None:
            stalled = now
        if now - stalled >= 4:
            raise TargetRuntimeError("navigation_combat_stopped", "无法确认最新战斗状态。",
                                     {"reason": "battle_state_unavailable"})
        sleep(delay)

    def ready():
        guard()
        return (not manual() and monotonic() - started <= .050
                and age + (monotonic() - now) * 1000 <= 50)

    while True:
        guard()
        version, options = control.snapshot(initial)
        if revision != version:
            allowed = enabled_taps(options)
            if allowed:
                status = host.request("session.status", {})
                if resume_generation is not None:
                    _check_resume(status, host.game_pid, host.pid, resume_generation)
                if (host.info.get("write_ready") is not True or host.info.get("control_ready") is not True
                        or not _neutral(status)):
                    raise TargetRuntimeError("combat_owner_busy", "宿主输入尚未就绪或正在被占用。")
                require_combat_actions(host, options)
            if controller and allowed:
                # Preserve an ongoing warning when the other switch changes.
                controller.policy.options = options
            else:
                controller = CombatController(options) if allowed else None
            revision = version
            last_phase = ""
            report("assist_config", "实时辅助设置已生效。" if allowed else MESSAGES["assist_idle"])

        started = monotonic()
        base_only = idle or not allowed
        try:
            if base_only:
                sample, rows = host.request("data.batch", {"items": BASE}, timeout=.38)
            else:
                sample, rows = _observe(host, include_timeline=timeline)
        except TargetRuntimeError as exc:
            # Transient read failures during a loading screen cannot authorize
            # input. The existing stall guard still catches a lost game.
            if not (exc.code == "public_sample_incomplete" or
                    exc.code == "public_host_rejected" and
                    exc.detail.get("reason") in ("NOT_READY", "STALE", "TIMEOUT")):
                raise
            if controller:
                controller.reset()
            wait_for_sample(monotonic(), .05)
            continue
        guard()
        now = monotonic()
        scene = rows[0]
        game, age = scene.get("time_s"), sample.get("sample_age_ms")
        idle = scene.get("in_combat") is not True or not allowed
        phase = _state(rows, allowed)
        if phase in ("assist_pause", "assist_conflict") or scene.get("paused") is True:
            last_game = None
        elif (not _finite(game) or not _finite(age) or not 0 <= age <= 50 or now - started > .050
              or sample.get("map", scene.get("map")) != scene.get("map") or sample.get("time_s", game) != game):
            if controller:
                controller.discard_slow_read()
            wait_for_sample(now, .02)
            continue
        elif game == last_game:
            wait_for_sample(now, .10 if idle else .01)
            continue
        else:
            if last_game is not None and game < last_game:
                raise TargetRuntimeError("combat_clock_changed", "游戏场景已变化，请重新开启实时辅助。")
            last_game = game

        if phase is None:
            # First tick after exploration has no enemy list. An incomplete
            # extended batch can fall back to warnings on the next fresh tick.
            if not base_only:
                timeline = False
            controller.reset()
            wait_for_sample(now, .01)
            continue
        if phase != "battle":
            stalled = None
            previous = None
            if controller and pawn is not None:
                controller.reset()
                pawn = None
            report(phase, MESSAGES[phase])
            sleep(.10)
            continue

        frame = _decode(rows)
        if frame is None:
            controller.reset()
            wait_for_sample(now, .02)
            continue
        stalled = None
        if pawn is not None and pawn != frame.pawn:
            controller.reset()
            previous = None
        pawn = frame.pawn
        if manual():
            manual_until = now + .12
        # Keep tracking warning onset during the player's attack. Only the
        # current frame can authorize a reaction after their input ends.
        if now < manual_until:
            frame = replace(frame, blocked="action_locked")
        action = controller.decide(frame, int(now * 1000))
        event = {}
        if action and not frame.blocked and control.submit(host, revision, action.action, allowed, ready):
            counts[action.action] += 1
            event.update(last_action=action.action, action_game_s=game)
        # These are observations, not proofs that a particular tap succeeded.
        # Only emit a cue on its leading edge, and never compare HP across pawns.
        if frame.defense_cue and (previous is None or previous.defense_cue != frame.defense_cue):
            event["cue"] = frame.defense_cue
        if previous and frame.health < previous.health:
            event["hp_drop"] = previous.health - frame.health
        if event or previous is None or frame.hits != previous.hits or last_phase != "battle":
            report("battle", MESSAGES["battle"], game_s=game, pawn_id=pawn,
                   health=frame.health, hits=frame.hits, **event)
        previous = frame
        sleep(max(0., 1/48 - (monotonic() - started)))


def run_assist(target, host_pid, initial, control, notify, *, resume_generation=None):
    binding = target.binding.pid, target.binding.hwnd

    def guard():
        try:
            check_target(target, binding)
        except TargetRuntimeError as exc:
            if exc.code == "combat_interrupted":
                raise asyncio.CancelledError from exc
            raise

    with target.operation():
        guard()
        with PublicHost(binding[0], host_pid) as host:
            if resume_generation is not None:
                if (host.game_pid, host.pid) != (binding[0], host_pid):
                    raise TargetRuntimeError("assist_session_changed", "游戏或宿主实例已变化，请重新检查连接。")
                _check_resume(host.info, binding[0], host_pid, resume_generation)
            try:
                _run(host, initial, control, guard, lambda: _manual_input(binding[1]), notify,
                     resume_generation=resume_generation)
            except asyncio.CancelledError:
                if not _neutral(host.request("session.status", {})):
                    raise TargetRuntimeError("input_result_unknown", "未能确认实时辅助输入已释放。")
                raise
