"""Single-owner, time-bounded combat assist using the existing PC bridge."""
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from math import ceil, hypot
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from .....aura_base.src.platform.contracts import TargetRuntimeError
from .. import bridge_io
from ..background_keyboard import BackgroundKeyboard
from ..movement_transport import TimedMovement
from .defense import DefenseOptions, DefensePolicy
from .query import READ, READ_SOLO, parse_frame
from .solo import SoloOptions, SoloPolicy


KEYS = {"parry": ("LK_Key_Mouse1", 55), "dodge": ("LK_Key_LeftShift", 55),
        "interrupt": ("LK_Key_Mouse0", 600), "attack": ("LK_Key_Mouse0", 35),
        "skill": ("LK_Key_E", 40), "ultimate": ("LK_Key_Q", 40)}


class _Approach:
    """Continuous WASD pursuit. A stale observation stream releases the hold within 160 ms."""

    _AXES = ((0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1))

    def __init__(self, target):
        self.target = target
        self.keyboard = self.hold = self.direction = None

    def stop(self):
        if self.hold is not None:
            self.hold.stop()
            self.hold = self.direction = None

    def close(self):
        try:
            self.stop()
        finally:
            if self.keyboard is not None:
                self.keyboard.close()

    def move(self, direction):
        right, forward = self._AXES[direction]
        length = hypot(right, forward)
        right, forward = right / length, forward / length
        if self.hold is not None and self.hold.renew_direction(right, forward):
            if direction == self.direction:
                return None
            change = "turn"
        else:
            if self.keyboard is None:
                self.keyboard = BackgroundKeyboard(self.target, 40, 0)
            self.hold = TimedMovement(self.target, self.target.binding.pid, self.keyboard)
            self.hold.start(right, forward, 160)
            change = "start"
        self.direction = direction
        return dict(command="approach", direction=direction, keys=self.hold.keys, change=change)


def _check(target, binding):
    scope = current_operation_scope()
    if scope is not None:
        scope.checkpoint()
        control = scope.run_control
        if control is not None and (control.paused or control.epoch != scope.input_epoch):
            raise TargetRuntimeError("combat_interrupted", "战斗任务已暂停，停止本次输入。")
    target.ensure_valid()
    if (target.binding.pid, target.binding.hwnd) != binding:
        raise TargetRuntimeError("combat_target_changed", "游戏窗口已改变。")


def _status(pid):
    result = bridge_io.exchange(pid, b"STATUS\n", operation="status", kind="combat",
                                timeout_ms=450, mutating=False)
    if (result.get("ok") is not True or result.get("pid") != pid
            or type(result.get("generation")) is not int
            or (result.get("payload") or {}).get("id") != "silver_city"):
        raise TargetRuntimeError("combat_incompatible", "未确认白银之城桥接。")
    return result["generation"]


def _click(pid, action):
    key, hold = KEYS[action]
    reply = bridge_io.exchange(pid, f"KEY_CLICK {key} {hold} 450\n".encode("ascii"),
                               operation="combat_" + action, kind="combat", timeout_ms=hold + 1200, mutating=True)
    if (reply.get("ok") is not True or reply.get("command") != "key_click" or reply.get("key") != key
            or reply.get("pressed") is not True or reply.get("released") is not True
            or reply.get("press_uncertain")):
        raise TargetRuntimeError("input_result_unknown", "战斗按键未确认，停止且不补按。")
    return reply


def run_defense(target, options: DefenseOptions, *, duration_s=90, observe_only=False, log=None):
    if not isinstance(options, DefenseOptions):
        raise ValueError("Invalid defense options")
    return _run(target, DefensePolicy(options), READ, duration_s, observe_only, log)


def run_solo(target, options: SoloOptions, *, duration_s=300, observe_only=False, log=None, resume_guide=None):
    if not isinstance(options, SoloOptions):
        raise ValueError("Invalid single-character options")
    return _run(target, SoloPolicy(options), READ_SOLO, duration_s, observe_only, log, resume_guide)


def _run(target, policy, query, duration_s, observe_only, log, resume_guide=None):
    if type(duration_s) is not int or not 1 <= duration_s <= 3600 or type(observe_only) is not bool:
        raise ValueError("Invalid combat options")
    pid = target.binding.pid
    binding = pid, target.binding.hwnd
    sent, decisions = Counter(), Counter()
    reason = "duration"
    frames = skipped = 0
    first = last = None
    with target.operation(), closing(_Approach(target)) as approach:
        _check(target, binding)
        generation = _status(pid)
        start = monotonic()
        deadline = start + duration_s
        status_due = start + .5
        while monotonic() < deadline:
            _check(target, binding)
            if monotonic() >= status_due:
                if generation != _status(pid):
                    raise TargetRuntimeError("combat_target_changed", "桥接会话已改变。")
                status_due = monotonic() + .5
            begin = monotonic()
            reply = bridge_io.exchange(pid, query, operation="combat_read", kind="combat",
                                       timeout_ms=450, mutating=False)
            raw = reply.get("result")
            if (reply.get("ok") is not True or reply.get("pid", pid) != pid
                    or reply.get("generation", generation) != generation or not isinstance(raw, str)):
                raise TargetRuntimeError("combat_read_failed", "未读到当前战斗状态。")
            if raw.startswith("stop|"):
                reason = raw.split("|", 1)[1]
                if (resume_guide is not None and not observe_only and last is not None
                        and reason in ("outside_fight", "menu", "no_control", "transition")):
                    approach.stop()
                    if resume_guide(deadline):
                        # Discard stale telegraphs, retaining the same pawn, time
                        # budget and monotonic E/Q cooldown across the interlude.
                        policy.reset()
                        reason = "duration"
                        continue
                break
            if not raw.startswith("C2|" if query == READ_SOLO else "C1|"):
                raise TargetRuntimeError("combat_bad_frame", "战斗数据版本不匹配，已停止。")
            try:
                frame = parse_frame(raw)
            except (ValueError, OverflowError) as exc:
                raise TargetRuntimeError("combat_bad_frame", "无法确认战斗状态，已停止。") from exc
            if last and (frame.level != last.level or frame.time_ms < last.time_ms):
                reason = "scene_changed"
                break
            frames += 1
            first = first or frame
            last = frame
            row = dict(at_ms=int((begin - start) * 1000), raw=raw)
            if frames == 1 and log:
                row["options"] = asdict(policy.options)
            if monotonic() - begin > .050:
                approach.stop()
                policy.reset()
                skipped += 1
                row["skipped"] = "slow_read"
            else:
                intent = (policy.step(frame, at_ms=row["at_ms"]) if isinstance(policy, SoloPolicy)
                          else policy.step(frame))
                if not isinstance(policy, SoloPolicy) or not policy.approaching:
                    approach.stop()
                if isinstance(policy, SoloPolicy) and policy.stop_reason:
                    reason = policy.stop_reason
                    if log:
                        log(dict(row, stop=reason))
                    break
                if intent:
                    decisions[intent.action] += 1
                    row["intent"] = asdict(intent)
                    if not observe_only:
                        _check(target, binding)
                        now = monotonic()
                        if now - begin <= .050 and now < deadline:
                            receipt = (approach.move(intent.direction) if intent.action == "approach"
                                       else _click(pid, intent.action))
                            if receipt is not None:
                                if intent.action in ("skill", "ultimate"):
                                    # The game may process the key after the read or the
                                    # dispatch. Count from confirmed release to avoid an early press.
                                    row["cast_confirmed_ms"] = ceil((monotonic() - start) * 1000)
                                    policy.mark_cast(row["cast_confirmed_ms"])
                                row["receipt"] = receipt
                                sent[intent.action] += 1
                        else:
                            approach.stop()
                            skipped += 1
                            row["skipped"] = "expired"
            if log:
                log(row)
            # At most one outstanding read. A key click owns its release.
            sleep(max(0, min(begin + 1 / 48, deadline) - monotonic()))
    return dict(reason=reason, frames=frames, elapsed_s=round(monotonic() - start, 3),
                observe_only=observe_only, decisions=dict(decisions), sent=dict(sent), skipped=skipped,
                hits_before=first.hits if first else None, hits_after=last.hits if last else None)
