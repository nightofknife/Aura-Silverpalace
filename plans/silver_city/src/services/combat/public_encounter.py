"""Run a single fight on an already bound public session. No stage/reward operations."""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict, replace
import json
import logging
from math import floor, hypot
from pathlib import Path
from time import monotonic, sleep, time

from .....aura_base.src.platform.contracts import TargetRuntimeError
from .bindings import KEYS
from .controller import CombatController
from .damage import DamageTrace, describe_damage
from .defense import DefenseOptions
from .observation import FULL, _check, _decode, _finite, _observe, _vec, _world, assists_off, motion_evidence
from .public_attack import enabled_taps, require_combat_actions, tap_action
from .solo import SoloOptions
from ..public_host import PublicHost


class _TimeLimit(Exception):
    """A normal end for a timed task, never permission for navigation to resume."""


def _neutral(status):
    return (isinstance(status, dict) and status.get("control_owned") is False and status.get("control_active") is False
            and status.get("control_faulted") is False and status.get("held_actions") == [])


_AXES = ((0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1))


def _axes(direction):
    right, forward = _AXES[direction]
    length = hypot(right, forward)
    return right / length, forward / length


class _Input:
    """Renew the original eight-way heading on one public lease, never tap movement."""

    def __init__(self, host, guard, record, deadline):
        self.host, self.guard, self.record, self.deadline = host, guard, record, deadline
        self.cid = self.direction = None
        self.seq = 0
        self.expires = 0.

    def stop(self):
        if self.cid is None:
            return
        cid, self.cid, self.direction = self.cid, None, None
        count, self.seq = self.seq, 0
        receipt = self.host.request("control.stop", {"control_id": cid})
        _check(isinstance(receipt, dict) and receipt.get("released") is True and receipt.get("active") is False
               and _neutral(self.host.request("session.status", {})),
               "combat_release_unconfirmed", "input_result_unknown")
        self.record("approach_released", updates=count)

    def approach(self, action, started):
        self.guard()
        now = monotonic()
        ttl = floor((min(self.deadline, started + .150) - now) * 1000)
        if now - started > .050 or ttl < 20 or (self.cid and now + .020 >= self.expires):
            self.stop()
            return False
        right, forward = _axes(action.direction)
        params = dict(right=right, forward=forward, pitch=0., yaw=0., lease_ms=ttl,
                      move_mode="continuous_move")
        method = "control.start"
        if self.cid is not None:
            method = "control.update"
            params.update(control_id=self.cid, seq=self.seq+1)
        try:
            reply = self.host.request(method, params)
        except TargetRuntimeError as exc:
            if (method != "control.update" or exc.code != "public_host_rejected"
                    or exc.detail.get("reason") != "CONTROL_EXPIRED"):
                raise
            self.stop()
            self.record("approach_expired")
            return False
        cid = reply.get("control_id") if isinstance(reply, dict) else None
        _check(isinstance(cid, str) and cid and (self.cid is None or cid == self.cid)
               and type(reply.get("seq")) is int and reply["seq"] == self.seq + 1,
               "combat_movement_unconfirmed", "input_result_unknown")
        self.cid, self.seq = cid, reply["seq"]
        _check(reply.get("move_mode") == "continuous_move" and reply.get("look_mode") == "axis"
               and reply.get("active") is True,
               "combat_movement_unconfirmed", "input_result_unknown")
        self.expires = now + ttl / 1000
        if self.direction != action.direction:
            self.record("approach", enemy=action.enemy.uid if action.enemy else None,
                        direction=action.direction, movement_reason=action.movement_reason,
                        distance_cm=round(action.enemy.distance_cm, 2) if action.enemy else None)
            self.direction = action.direction
        return True

    def press(self, action, started):
        self.stop()
        self.guard()
        now = monotonic()
        if now - started > .050 or now + KEYS[action][1] / 1000 > self.deadline:
            self.record("tap_skipped", action=action, age_ms=round((now-started)*1000, 2),
                        reason="stale" if now-started > .050 else "deadline")
            return None
        return tap_action(self.host, action)


def _run(host, guard, record, timeout_s, options, observe_only, resume_guide, flash_reader=None):
    if not observe_only:
        _check(host.info.get("write_ready") is True and host.info.get("control_ready") is True
               and _neutral(host.info), "combat_owner_busy")
        require_combat_actions(host, options)
    start = monotonic()
    controller = CombatController(options)
    damage = DamageTrace()
    permitted = enabled_taps(options)

    def active_guard():
        guard()
        if monotonic() >= start + timeout_s:
            raise _TimeLimit

    controls = _Input(host, active_guard, record, start + timeout_s)
    last_game, last_frame, missing_since, last_out, pawn = None, -1., None, None, None
    last_charge, last_enemy_hp = None, {}
    pending = None
    enemy_hp_drop_frames = 0
    observed_actions = Counter()
    frames = skipped = hp_drops = 0
    first_hits = last_hits = None
    level = None
    initial_hp = low_hp = last_hp = None
    last_skill = None
    sent, decisions = controller.sent, controller.decisions
    released = False
    seen = False
    guide_pending = False
    reason = "stopped"
    failure = None

    def check_stall(now):
        # A minimized client can keep replying without advancing the game.
        # Give stale, duplicate and incomplete frames the same recovery window.
        nonlocal missing_since
        if missing_since is None:
            missing_since = now
        _check(now - missing_since < 4., "battle_state_unavailable")

    try:
        while monotonic()-start < timeout_s:
            guard()
            t = monotonic()
            sample, rows = _observe(host)
            active_guard()
            now = monotonic()
            age = sample.get("sample_age_ms")
            world = _world(rows)
            scene, pl, _, res = world
            if pawn is None:
                pawn = int(res["pawn_id"])
                level = scene["map"]
                initial_hp = low_hp = res["health"]
            _check(scene["map"] == level and sample.get("map", level) == level
                   and sample.get("time_s", scene["time_s"]) == scene["time_s"], "scene_changed")
            _check(int(res["pawn_id"]) == pawn, "character_changed")
            game = scene["time_s"]
            _check(last_game is None or game >= last_game, "game_clock_changed")
            if not _finite(age) or age < 0 or age > 50 or now-t > .050:
                damage.reset()
                retry = (_finite(age) and age >= 0 and scene["in_combat"] and len(rows) == len(FULL)
                         and assists_off(rows[5].get("game_state")))
                if retry:
                    controller.discard_slow_read()
                else:
                    controller.reset()
                controls.stop()
                pending = None
                record("reset", reason="slow_read", preserve_warning=retry,
                       read_ms=round((now-t)*1000, 2), sample_age_ms=age if _finite(age) else None)
                skipped += 1
                last_out = None
                check_stall(now)
                sleep(.02)
                continue
            gs = rows[5].get("game_state") if len(rows) == len(FULL) else None
            if scene["in_combat"] and len(rows) == len(FULL) and not assists_off(gs):
                reason = "assist_not_off"
                break
            duplicate = game == last_game
            last_game = game
            if not scene["in_combat"]:
                damage.reset()
                controls.stop()
                pending = None
                if not duplicate:
                    missing_since = None
                else:
                    check_stall(now)
                walking = (scene.get("world_state") == 1 and pl.get("grounded") is True
                           and pl.get("move_input_ignored") is False and _vec(pl.get("velocity_cm_s"))
                           and hypot(*pl["velocity_cm_s"]) <= 3)
                last_out = (last_out or now) if walking else None
                if last_out is not None and now-last_out >= .55:
                    if guide_pending and not observe_only and resume_guide is not None:
                        active_guard()
                        _check(_neutral(host.request("session.status", {})), "combat_release_unconfirmed",
                               "input_result_unknown")
                        if resume_guide(start + timeout_s):
                            active_guard()
                            _check(_neutral(host.request("session.status", {})), "combat_owner_busy")
                            controller.reset()
                            record("reset", reason="guide")
                            last_out = None
                            last_enemy_hp.clear()
                            guide_pending = False
                            continue
                    reason = "outside_fight"
                    break
                sleep(.065)
                continue
            last_out = None
            seen = True
            frame = _decode(rows, world) if len(rows) == len(FULL) else None
            if frame is None:
                damage.reset()
                controls.stop()
                pending = None
                controller.reset()
                record("reset", reason="incomplete_frame")
                skipped += 1
                check_stall(now)
                sleep(.045)
                continue
            if duplicate:
                # An invalid binding, a lock or a delayed tick must also stop a held direction.
                if (frame.blocked or not frame.can_move or now + .020 >= controls.expires):
                    controls.stop()
                check_stall(now)
                sleep(max(.001, 1/48 - (monotonic()-t)))
                continue
            damage.observe(frame.time_ms, pl["center_cm"], rows[4].get("timeline"))
            if last_hp is not None and res["health"] < last_hp:
                hp_drops += 1
                evidence = damage.evidence()
                if level.startswith("Dun_"):
                    logging.getLogger(__name__).info("%s", describe_damage(last_hp, res["health"], evidence))
                record("health_drop", before=last_hp, after=res["health"],
                       at_ms=int((t-start)*1000), game_ms=frame.time_ms,
                       hits_before=last_hits, hits_after=frame.hits,
                       tracked=[dict(uid=e.uid, instance=e.instance) for e in frame.enemies],
                       evidence=evidence)
            low_hp, last_hp = min(low_hp, res["health"]), res["health"]
            if not frames:
                first_hits = frame.hits
            last_hits = frame.hits
            frames += 1
            guide_pending = True
            missing_since = None
            skill = gs.get("running_skill")
            active = gs.get("running_skill_active") is True or gs.get("in_execute_skill") is True
            resources = dict(skill=skill, stamina=res["stamina"], ultimate=gs.get("ultimate_current"),
                             ultimate_sequence=gs.get("ultimate_sequence"), skill_ready=gs.get("skill_ready"),
                             ultimate_ready=gs.get("ultimate_ready"), feet_cm=pl["feet_cm"], hp=last_hp)
            # Correlate only a distinct action transition with the most recent
            # input. Repeated frames of one animation are never extra casts.
            if pending is not None:
                name, index, requested_at, prior_skill = pending
                if now-requested_at > .55:
                    pending = None
                elif active and type(skill) is int and skill >= 0 and skill != prior_skill:
                    observed_actions[name] += 1
                    record("action_after_tap", action=name, tap_index=index, game_s=game,
                           elapsed_ms=round((now-requested_at)*1000), **resources)
                    pending = None
            current_hp = {(e.uid, e.instance): e.health for e in frame.enemies}
            damaged = any(k in last_enemy_hp and h < last_enemy_hp[k]-1e-6 for k,h in current_hp.items())
            if damaged:
                enemy_hp_drop_frames += 1
            last_enemy_hp.update(current_hp)
            if (now-last_frame >= .10 or damaged or last_charge != gs.get("ultimate_current")
                    or last_skill != skill):
                record("frame", game_s=game,
                       enemies=[(e.uid,round(e.distance_cm),e.health,e.warning) for e in frame.enemies],
                       damage_seen=damaged, **resources)
                last_frame, last_charge, last_skill = now, gs.get("ultimate_current"), skill
            _check(not (last_hp < initial_hp and last_hp <= 300), "critical_health")
            at_ms = int((t-start)*1000)
            if (flash_reader and frame.level.startswith("Dun_") and len(frame.enemies) == 1
                    and frame.enemies[0].pose and frame.enemies[0].pose.hint_mask is not None):
                color, age_ms = flash_reader(monotonic())
                if color in ("yellow", "red") and type(age_ms) is int and 0 <= age_ms <= 500:
                    frame = replace(frame, flash=color, flash_age_ms=age_ms)
            action = controller.decide(frame, at_ms)
            record("decision", at_ms=at_ms, frame=frame, intent=action, source_rows=rows,
                   evading_area=controller.evading_area,
                   sample_age_ms=age, read_ms=round((now-t)*1000, 2))
            _check(not controller.stop_reason, controller.stop_reason or "policy_stopped")
            if observe_only:
                if action:
                    record("intent", intent=asdict(action), game_s=game)
                sleep(max(0., 1/48 - (monotonic()-t)))
                continue
            if not controller.keep_moving(action):
                controls.stop()
            if action and action.action == "approach":
                if not controls.approach(action, t):
                    skipped += 1
            elif action:
                name = action.action
                _check(name in permitted, "unexpected_action")
                requested_at = monotonic()
                receipt = controls.press(name, t)
                if receipt:
                    cast_at = controller.confirmed(name, monotonic() - start)
                    pending = name, sent[name], requested_at, skill if active else None
                    record("tap_receipt" if name == "attack" else "action_receipt",
                           action=name, tap_index=sent[name], hold_ms=receipt["hold_ms"], cast_confirmed_ms=cast_at,
                           requested_ms=round((requested_at-start)*1000, 2),
                           confirmed_ms=round((monotonic()-start)*1000, 2),
                           key=receipt["key"], enemy=action.enemy.uid if action.enemy else None, game_s=game,
                           distance_cm=round(action.enemy.distance_cm, 2) if action.enemy else None,
                           warning=action.enemy.warning if action.enemy else None,
                           source_object=getattr(action, "source_object", None),
                           trigger=getattr(action, "trigger", None), move_clip=getattr(action, "move_clip", None),
                           move_phase_ms=action.elapsed_ms if getattr(action, "move_clip", None) else None,
                           eta_ms=getattr(action, "eta_ms", None),
                           prior_skill=skill if active else None, **resources)
                else:
                    skipped += 1
            sleep(max(0., 1/48 - (monotonic()-t)))
        else:
            reason = "duration"
    except _TimeLimit:
        reason = "duration"
    except BaseException as exc:
        failure = exc
        if isinstance(exc, TargetRuntimeError):
            reason = exc.detail.get("reason") or exc.code
        raise
    finally:
        try:
            controls.stop()
            released = _neutral(host.request("session.status", {}))
            if not observe_only:
                _check(released, "combat_release_unconfirmed", "input_result_unknown")
        except TargetRuntimeError as cleanup:
            if failure is None:
                reason = "combat_release_unconfirmed"
                raise
            if isinstance(failure, TargetRuntimeError):
                failure.detail["cleanup_error"] = cleanup.code
        finally:
            if isinstance(failure, TargetRuntimeError):
                failure.detail["input_released"] = released
            elapsed = round(monotonic()-start, 3)
            hits = (last_hits-first_hits if first_hits is not None and last_hits is not None
                    and last_hits >= first_hits else None)
            report = dict(reason=reason, seen=seen, frames=frames, skipped=skipped, hits=hits, hp_drops=hp_drops,
                          decisions=dict(decisions), elapsed_s=elapsed, observe_only=observe_only,
                          hits_before=first_hits, hits_after=last_hits,
                          health_before=initial_hp, health_after=last_hp, min_health=low_hp,
                          attack_followed_by_action=observed_actions["attack"],
                          observed_actions=dict(observed_actions),
                          enemy_hp_drop_frames=enemy_hp_drop_frames,
                          sent=dict(sent), released=released, duration_s=elapsed)
            record("end", **report)
    return report


def run_encounter(host, *, guard, log_path=None, expected_epoch=None, timeout_s=90, options=None,
                  observe_only=False, log=None, resume_guide=None, flash_reader=None):
    """Handle a single encounter on the bound session, without entering or claiming a stage."""
    _check(callable(guard) and _finite(timeout_s) and 0 < timeout_s <= 3600
           and type(observe_only) is bool and (log is None or callable(log))
           and (resume_guide is None or callable(resume_guide)), "invalid_battle_arguments")
    if options is None:
        options = SoloOptions()
    if not isinstance(options, (SoloOptions, DefenseOptions)):
        raise ValueError("Expected SoloOptions or DefenseOptions.")

    def checked():
        _check(guard() is not False, "manual_takeover", "movement_interrupted")

    checked()
    _check(expected_epoch is None or expected_epoch == host.epoch, "combat_scene_changed")
    path = Path(log_path) if log_path else None
    with path.open("x", encoding="utf8") if path else nullcontext() as stream:
        def record(kind, **data):
            if not stream and log is None:
                return
            if kind == "decision":
                data["motion"] = motion_evidence(data.pop("source_rows"))
                data["frame"] = asdict(data["frame"])
                if data["intent"] is not None:
                    data["intent"] = asdict(data["intent"])
            row = dict(kind=kind, at=time(), **data)
            if stream:
                print(json.dumps(row, ensure_ascii=False, allow_nan=False), file=stream, flush=True)
            if log is not None:
                log(row)

        record("open", scene_epoch=host.epoch, mode="solo" if isinstance(options, SoloOptions) else "defense",
               options=asdict(options))
        try:
            report = _run(host, checked, record, timeout_s, options, observe_only, resume_guide, flash_reader)
        except TargetRuntimeError as exc:
            record("error", code=exc.code, reason=exc.detail.get("reason"))
            raise
        checked()
        if path:
            report["recording"] = str(path)
        return report


def fight(game_pid, host_pid, *, guard, log_path=None, expected_epoch=None, timeout_s=90, options=None):
    """Standalone encounter for a caller without a ground session."""
    _check(callable(guard) and guard() is not False, "manual_takeover", "movement_interrupted")
    with PublicHost(game_pid, host_pid) as host:
        result = run_encounter(host, guard=guard, log_path=log_path, expected_epoch=expected_epoch,
                               timeout_s=timeout_s, options=options)
        if result["reason"] == "duration":
            raise TargetRuntimeError("navigation_combat_stopped", "duration_limit",
                                     {"reason": "duration_limit", "input_released": result["released"]})
        return result
