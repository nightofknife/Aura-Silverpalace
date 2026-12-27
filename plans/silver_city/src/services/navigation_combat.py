"""Synchronous handoff of one released PC ground walk to the current battle."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from inspect import getattr_static
import json
from math import dist
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .combat.solo import SoloOptions
from .device_navigation import feet
from .interaction_landing import _xyz
from .navigation_interrupt import verify_handoff


def combat_options(value, handler=None):
    if value is False:
        return None
    if handler is not None or (value is not True and not isinstance(value, SoloOptions)):
        raise ValueError("Choose either auto_combat (True or SoloOptions) or on_combat.")
    return SoloOptions() if value is True else value


def _run_current(trip, target, fight, guard, recording):
    """No navigation input or second session while the fighter owns the player."""
    from .public_navigation import PublicGroundSession

    if isinstance(trip.session, PublicGroundSession):
        from .combat import run_combat

        host = trip.session.host
        if host.game_pid != target.binding.pid or host.pid != trip.session.public_host_pid:
            raise TargetRuntimeError("motion_target_changed", "战斗接管时游戏或宿主已变化。")
        result = run_combat(target, trip.auto_combat, host=host, check=guard, log_path=recording,
                            expected_epoch=fight["sample"]["generation"], duration_s=300)
        if result.get("released") is not True or result.get("reason") != "outside_fight":
            raise TargetRuntimeError("navigation_combat_stopped", "战斗退出或输入释放未确认，停止续走。",
                                     dict(combat=result))
        return result

    from .combat.live import run_solo

    def write(row):
        stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False)+"\n")

    # A world observation can lead the battle input state during the initial
    # animation. Retry only reads which have never produced a combat frame.
    ready_by = monotonic()+4.
    # Use only an explicitly attached host. Dynamic proxies may manufacture
    # arbitrary attributes on access, including a nonexistent control owner.
    host = (getattr(trip.session, "_desktop_host", None)
            if getattr_static(trip.session, "_desktop_host", None) is not None else None)
    extra = {"host": host} if host is not None else {}
    with recording.open("x", encoding="utf8") if recording else nullcontext() as stream:
        while True:
            guard()
            result = run_solo(target, trip.auto_combat, duration_s=300,
                              log=write if stream else None, check=guard,
                              expected_generation=fight["sample"]["generation"], **extra)
            reason = result["reason"]
            if result["frames"] or reason not in ("transition", "no_control", "menu", "outside_fight"):
                break
            probe = trip.session.motion_sampler(interaction=True, timeout_ms=400).sample()
            if (probe.get("world") or {}).get("in_combat") is False:
                break
            verify_handoff(fight, probe, combat=True)
            if monotonic() >= ready_by:
                raise TargetRuntimeError("navigation_combat_not_ready", "Combat control did not become available.",
                                         dict(reason=reason))
            sleep(.08)
    # run_solo closes its owned movement before returning. A transition can
    # precede the final world observation. A menu or a failed action never
    # grants permission to start walking.
    if reason not in ("outside_fight", "transition", "no_control"):
        raise TargetRuntimeError("navigation_combat_stopped", "Combat stopped without a confirmed exit.",
                                 dict(combat=result))
    return result


def handle_combat(trip, interruption, route, previous):
    """Both callers and the built-in policy get the same verified ownership boundary."""
    if (not route or not previous or not (trip.on_combat or trip.auto_combat)
            or (interruption.detail or {}).get("input_released") is not True):
        raise interruption
    target = getattr(trip.session, "target", None)
    binding = ((target.binding.pid, getattr(target.binding, "hwnd", None))
               if target is not None else None)

    def guard():
        if (target is not getattr(trip.session, "target", None)
                or target is not None and (target.binding.pid, getattr(target.binding, "hwnd", None)) != binding):
            raise TargetRuntimeError("motion_target_changed", "The session target changed during combat.")
        trip.check()
        trip.check_keys()

    guard()
    fight = trip.session.motion_sampler(interaction=True, timeout_ms=400).sample()
    verify_handoff(previous, fight, combat=True)
    if not _xyz(feet(fight)):
        raise TargetRuntimeError("navigation_state_lost", "No reliable player position at combat handoff.")
    guard()
    event = dict(input_released=True, route_revision=route["route_revision"], target=route["target"],
                 feet_cm=feet(fight), detail=interruption.detail)
    recording = None
    if trip.record and trip.auto_combat:
        folder = Path("logs/silver_city/combat")
        folder.mkdir(exist_ok=True, parents=True)
        recording = (folder/f"walk-{uuid4().hex}.jsonl").resolve()
    info = dict(encounter=len(trip.encounters)+1, trigger=interruption.code,
                recording=str(recording) if recording else None)
    trip.emit("combat_start", **info, **event)
    started = monotonic()
    try:
        if trip.auto_combat:
            result = _run_current(trip, target, fight, guard, recording)
        else:
            if trip.on_combat(deepcopy(dict(stage="combat", **event))) is not True:
                raise interruption
            result = dict(reason="callback")
        guard()
        ended = monotonic()
        trip.emit("combat_end", **info, report=result, input_released=True)
        # A callback already promises a settled exit. Built-in combat can see
        # outside_fight slightly before the navigation reader clears its flag.
        state = (trip.stand(settle_push=True, wait_exit=True) if trip.auto_combat
                 else trip.stand(settle_push=True))
        verify_handoff(fight, state)
        guard()
    except TargetRuntimeError as exc:
        trip.emit("combat_stopped", **info, error=exc.code)
        raise
    receipt = dict(**info, route_revision=event["route_revision"], report=result,
                   start_cm=feet(fight), feet_cm=feet(state),
                   displacement_cm=round(dist(feet(fight)[:2], feet(state)[:2]), 2),
                   combat_s=round(ended-started, 3), recovery_s=round(monotonic()-ended, 3))
    trip.encounters.append(receipt)
    trip.emit("combat_recovered", **receipt)
    return state
