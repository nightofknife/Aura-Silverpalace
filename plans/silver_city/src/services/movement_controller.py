"""One measured ground movement, optionally combined with a jump, sprint or turn."""
from __future__ import annotations

from dataclasses import dataclass
from math import dist, hypot
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .camera_controller import CameraController, Turn, wrap
from .movement_samples import Sample, measure, stationary


@dataclass(frozen=True)
class Move:
    forward: float = 0
    right: float = 0
    duration_ms: int | None = None
    gait: str = "keep"
    sprint: bool = False
    jump: bool = False
    jump_at_ms: int | None = None
    yaw: float = 0
    pitch: float = 0
    restore_gait: bool = True

    def __post_init__(self):
        def invalid(message):
            raise TargetRuntimeError("movement_invalid", message)

        for value, limit in ((self.forward, 1), (self.right, 1), (self.yaw, 180), (self.pitch, 90)):
            if type(value) not in (int, float) or not -limit <= value <= limit:
                invalid("Expected finite movement axes and relative angles within range.")
        if self.gait not in ("keep", "walk", "run") or any(
                type(v) is not bool for v in (self.jump, self.sprint, self.restore_gait)):
            invalid("Invalid gait or flags.")
        if self.duration_ms is None:
            object.__setattr__(self, "duration_ms", 1500 if self.sprint else 500)
        if type(self.duration_ms) is not int or not 50 <= self.duration_ms <= 5000:
            invalid("Movement duration must be 50 to 5000 ms.")
        if not self.moving and (not self.jump or self.sprint or self.yaw or self.pitch or self.gait != "keep"):
            invalid("Specify forward/right axes, or request a standing jump.")
        if self.sprint and (self.duration_ms < 200 or self.gait == "walk"):
            invalid("A sprint requires at least 200 ms and cannot request walking.")
        if self.jump_at_ms is not None and (not self.jump or type(self.jump_at_ms) is not int):
            invalid("A jump offset must be an integer and requires jump=true.")
        if self.jump:
            if not self.moving and self.jump_offset:
                invalid("A standing jump starts immediately.")
            if self.moving and not (250 if self.sprint else 0) <= self.jump_offset <= self.duration_ms - 70:
                invalid("Allow time for the jump key and any preceding sprint.")

    @property
    def jump_offset(self):
        if self.jump_at_ms is not None:
            return self.jump_at_ms
        return min(950, self.duration_ms - 85) if self.sprint else 140 if self.moving else 0

    @property
    def moving(self):
        return bool(self.forward or self.right)

    @property
    def axes(self):
        scale = max(1., hypot(self.forward, self.right))
        return self.right / scale, self.forward / scale


class MovementController:
    """Also supplies CameraIO so a turn never blocks timed keys or motion observations."""

    def __init__(self, io, *, clock=monotonic):
        self.io = io
        self.clock = clock
        self.samples = []
        self.held = {}
        self.pending = []
        self.sent = {}
        self.started = self.until = None
        self._progress = None

    def _sample(self):
        start = self.clock()
        pose = self.io.pose()
        end = self.clock()
        if pose.feet is None or end - start > .30:
            raise TargetRuntimeError("movement_pose_unavailable", "Missing or delayed feet coordinates.")
        current = Sample((start + end) / 2, pose, (end-start)*1000)
        if self.samples:
            previous = self.samples[-1]
            dt = current.time - previous.time
            if dt < 0 or dt > .40 or dist(current.xyz, previous.xyz) > 100 + 3000 * dt:
                raise TargetRuntimeError("movement_pose_gap", "Position or sample time changed abruptly.")
        self.samples.append(current)
        if (self.io.axes.started_at is not None and self.io.axes.stopped_at is None
                and self.until is not None and end < self.until):
            if self._progress is None or dist(current.xyz[:2], self._progress.xyz[:2]) >= 2:
                self._progress = current
            elif current.time - self._progress.time > .85:
                raise TargetRuntimeError("movement_stalled", "No horizontal progress while moving.",
                                         {"last": current.pose.summary()})
        return pose

    def _tick(self):
        self.io.check()
        for key, end in tuple(self.held.items()):
            if self.clock() >= end:
                self.io.key_up(key)
                del self.held[key]
        if self.io.axes.started_at is not None and self.clock() >= self.until:
            self.io.axes.stop()
        while self.pending and self.clock() >= self.pending[0][0]:
            due, key = self.pending.pop(0)
            if self.clock() >= self.until or self.clock() - due > .12:
                raise TargetRuntimeError("movement_key_late", "Missed the scheduled action.", {"key": key})
            self.io.key_down(key)
            self.sent[key] = self.clock()
            self.held[key] = self.sent[key] + .075

    def check(self):
        self._tick()
        if not self.samples or self.clock() - self.samples[-1].time >= .05:
            self._sample()
            self._tick()

    def pose(self):
        self._tick()
        return self._sample()

    def look(self, pitch, yaw):
        self.io.look(pitch, yaw)

    def stop(self):
        # CameraController calls this when braking the camera, even mid-stride.
        self.io.stop_look()

    def wait(self, seconds):
        end = self.clock() + seconds
        while True:
            self.check()
            remaining = end - self.clock()
            if remaining <= 0:
                break
            self.io.wait(min(.015, remaining))

    def _release(self):
        failures = []
        try:
            self.io.axes.stop()
        except Exception as exc:
            failures.append(getattr(exc, "code", str(exc)))
        for key in tuple(self.held):
            try:
                self.io.key_up(key)
                del self.held[key]
            except Exception as exc:
                failures.append(getattr(exc, "code", str(exc)))
        if failures:
            raise TargetRuntimeError("movement_stop_unknown", "Unable to confirm movement cleanup.",
                                     {"failures": failures})

    def _settle(self, since, *, timeout=3.5):
        until = self.clock() + timeout
        while self.clock() < until:
            self.io.check()
            self._sample()
            if stationary(self.samples, since):
                return
            self.io.wait(.025)
        raise TargetRuntimeError("movement_not_settled", "No stable 3D position after release.",
                                 {"last": self.samples[-1].pose.summary()})

    def _ready(self):
        self.samples.clear()
        self.io.check()
        self._sample()
        self._settle(self.samples[0].time, timeout=.55)
        self.samples[:] = self.samples[-1:]

    def wait_for_stop(self):
        self._settle(self.clock())
        return self.samples[-1].pose

    def _execute(self, move):
        if move.pitch and not -90 <= self.samples[-1].pose.pitch + move.pitch <= 90:
            raise TargetRuntimeError("movement_invalid", "Requested pitch is out of bounds.")
        self.io.check()
        if move.moving:
            self.io.axes.start(*move.axes, move.duration_ms, sprint=move.sprint)
            self.started = self.io.axes.started_at
        else:
            self.started = self.clock()
        self.until = self.started + (move.duration_ms / 1000 if move.moving else .15)
        if move.jump:
            self.pending.append((self.started + move.jump_offset / 1000, "space"))
        self.check()
        turn = None
        if move.yaw or move.pitch:
            turn = CameraController(self, clock=self.clock).turn(Turn(yaw=move.yaw, pitch=move.pitch))
        self.wait(max(0., self.until - self.clock()))
        return turn

    def run(self, move: Move, *, include_samples=False):
        initial = self.io.gait()
        self._ready()
        applied = initial
        # Starting a sprint can itself switch the base gait from walk to run.
        desired = "keep" if move.sprint else move.gait
        if desired != "keep" and initial != desired:
            applied = self.io.set_gait(desired)
            self._ready()
        try:
            turn = self._execute(move)
        finally:
            self._release()
        released = self.io.axes.stopped_at if move.moving else self.until
        jump_at = self.sent.get("space")
        # A quiet frame before take-off, or at the apex, cannot confirm landing.
        self._settle(max(released, jump_at + .55 if jump_at is not None else released))
        if move.sprint:
            # The normal key-up may have happened in mid-air. After settling
            # also release the game action, never press Shift a second time.
            self.io.release_sprint()
        final = self.io.gait()
        after_motion = final
        if move.restore_gait and final != initial:
            final = self.io.set_gait(initial)
        result = measure(self.samples, self.started, released, forward=move.forward, right=move.right,
                         jump_at=jump_at, sprint_at=self.started if move.moving else None)
        result.update(initial_gait=initial, applied_gait=applied, gait_after_motion=after_motion,
                      final_gait=final, turn=turn, requested_ms=move.duration_ms if move.moving else 0,
                      sprint_requested=move.sprint, sprint_release_confirmed=move.sprint,
                      released=True, stationary=True, keys=[*self.io.axes.keys, *self.sent],
                      axis_updates=self.io.axes.messages,
                      axes={"right": move.axes[0], "forward": move.axes[1]})
        if include_samples:
            result["trace"] = [s.summary(self.started) for s in self.samples]
        if move.moving and (result["path_xy_cm"] < 1 or result["along_cm"] < result["path_xy_cm"] * .5):
            raise TargetRuntimeError("movement_not_observed", "Expected directional motion was not observed.", result)
        if move.jump and not result.get("jump_observed"):
            raise TargetRuntimeError("movement_jump_unconfirmed", "No clear rise and descent.", result)
        if move.sprint and not result.get("sprint_observed"):
            raise TargetRuntimeError("movement_sprint_unconfirmed", "No sustained sprint speed.", result)
        if not move.sprint and result.get("sprint_observed"):
            raise TargetRuntimeError("movement_speed_unexpected", "Unexpected sustained speed without sprint.", result)
        if turn is not None:
            for axis in ("yaw", "pitch"):
                requested = getattr(move, axis)
                actual = result["after"][axis]
                error = turn[f"target_{axis}"] - actual
                if axis == "yaw":
                    error = wrap(error)
                result[f"{axis}_error"] = round(error, 4)
                if abs(requested) > turn["tolerance"] and (
                        abs(error) > turn["tolerance"] or result[f"{axis}_while_moving"] * requested <= 0):
                    raise TargetRuntimeError("movement_turn_unconfirmed", "No confirmed simultaneous turn.", result)
        return {**result, "verified": True}
