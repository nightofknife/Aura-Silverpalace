"""Angle feedback for Silver Palace. No desktop input, WASD or navigation policy."""
from __future__ import annotations

from dataclasses import dataclass
from math import atan2, ceil, degrees, dist, hypot, isfinite
from time import monotonic
from typing import Protocol

from ....aura_base.src.platform.contracts import TargetRuntimeError


def _number(value):
    return type(value) in (float, int) and -1e12 <= value <= 1e12 and isfinite(value)


def wrap(deg):
    """Shortest signed yaw, keeping the requested sign for the 180° tie."""
    value = (deg + 180) % 360 - 180
    return 180.0 if value == -180 and deg > 0 else value


def validate_hold(pitch, yaw, duration_ms, tick_ms):
    if (not all(_number(v) and -1 <= v <= 1 for v in (pitch, yaw))
            or type(duration_ms) is not int or not 1 <= duration_ms <= 30000
            or type(tick_ms) is not int or not 1 <= tick_ms <= 1000):
        raise TargetRuntimeError("camera_request_invalid", "Invalid look axes, duration or tick interval.")


@dataclass(frozen=True)
class Pose:
    pitch: float
    yaw: float
    location: tuple[float, float, float]
    character_yaw: float
    feet: tuple[float, float, float] | None = None

    def __post_init__(self):
        if len(self.location) != 3 or not all(map(_number, (self.pitch, self.yaw, *self.location, self.character_yaw))):
            raise TargetRuntimeError("camera_pose_invalid", "Invalid camera or character coordinates.")
        if self.feet is not None and (len(self.feet) != 3 or not all(map(_number, self.feet))):
            raise TargetRuntimeError("movement_pose_invalid", "Invalid feet coordinates.")

    def summary(self):
        result = {"pitch": self.pitch, "yaw": self.yaw, "character_xyz_cm": list(self.location),
                  "character_yaw": self.character_yaw}
        if self.feet is not None:
            result["feet_xyz_cm"] = list(self.feet)
        return result


@dataclass(frozen=True)
class Turn:
    mode: str = "relative"
    yaw: float | None = None
    pitch: float | None = None
    x: float | None = None
    y: float | None = None
    tolerance: float = .35
    timeout_ms: int = 12000

    def __post_init__(self):
        def invalid(message):
            raise TargetRuntimeError("camera_request_invalid", message)

        if self.mode not in ("relative", "absolute", "point"):
            invalid("Expected relative, absolute or point.")
        if not all(v is None or _number(v) for v in (self.yaw, self.pitch, self.x, self.y)):
            invalid("Coordinates and angles must be finite numbers.")
        if self.mode == "point":
            if self.x is None or self.y is None or self.yaw is not None:
                invalid("Point mode requires x and y, without yaw.")
        elif self.x is not None or self.y is not None or (self.pitch is None and self.yaw is None):
            invalid("Expected yaw or pitch without coordinates.")
        if self.mode == "relative" and self.yaw is not None and abs(self.yaw) > 360:
            invalid("A single relative turn is limited to one revolution.")
        if self.pitch is not None and abs(self.pitch) > (180 if self.mode == "relative" else 90):
            invalid("Pitch cannot reach the requested angle.")
        if not _number(self.tolerance) or not .05 <= self.tolerance <= 3:
            invalid("Tolerance must be 0.05 to 3 degrees.")
        if type(self.timeout_ms) is not int or not 500 <= self.timeout_ms <= 30000:
            invalid("Timeout must be 500 to 30000 milliseconds.")

    def bearing(self, pose):
        dx, dy = self.x - pose.location[0], self.y - pose.location[1]
        if hypot(dx, dy) < 1:
            raise TargetRuntimeError("camera_point_too_close", "No bearing within 1 cm of the player.")
        return degrees(atan2(dy, dx))


class CameraIO(Protocol):
    def check(self) -> None: ...
    def wait(self, seconds: float) -> None: ...
    def pose(self) -> Pose: ...
    def look(self, pitch: float, yaw: float) -> None: ...
    def stop(self) -> None: ...


class CameraController:
    """Single-operation controller. The owner serializes access to the game."""

    def __init__(self, io: CameraIO, *, clock=monotonic):
        self.io = io
        self.clock = clock
        self.started = clock()
        self.commands = 0
        self.reads = 0
        self.armed = False
        self.total_yaw = 0.0
        self.last = self.first = None

    def _check(self):
        self.io.check()
        if self.clock() >= self.deadline:
            raise TargetRuntimeError("camera_timeout", "Camera did not settle before the deadline.", self._stats())

    def _read(self):
        self._check()
        pose = self.io.pose()
        if self.last is None:
            self.first = pose
        else:
            self.total_yaw += wrap(pose.yaw - self.last.yaw)
        self.last = pose
        self.reads += 1
        self._check()
        return pose

    def _stats(self):
        result = {"commands": self.commands, "samples": self.reads,
                  "elapsed_ms": round(1000 * (self.clock() - self.started), 2)}
        if self.last is not None:
            result.update(before=self.first.summary(), after=self.last.summary(),
                          delta_yaw=round(self.total_yaw, 5), delta_pitch=round(self.last.pitch - self.first.pitch, 5),
                          character_displacement_cm=round(dist(self.last.location, self.first.location), 3))
        return result

    def _send(self, pitch, yaw):
        self._check()
        self.armed = True
        self.io.look(pitch, yaw)
        self.commands += 1

    def _stop(self):
        if self.armed:
            self.armed = False
            # Only release our look axes. CLEAR also stops an independent MOVE.
            self.io.stop()

    def _settle(self, tolerance):
        was_moving = self.armed
        self._stop()
        # Client smoothing can continue for ~160 ms after the last input.
        if was_moving:
            self.io.wait(.17)
        previous = self._read()
        while True:
            self.io.wait(.055)
            current = self._read()
            drift = max(abs(wrap(current.yaw - previous.yaw)), abs(current.pitch - previous.pitch))
            if drift <= min(.02, tolerance * .08):
                return drift
            previous = current

    def turn(self, goal: Turn):
        self.deadline = self.started + goal.timeout_ms / 1000
        first = self._read()
        pitch = first.pitch if goal.pitch is None else goal.pitch
        if goal.mode == "relative" and goal.pitch is not None:
            pitch += first.pitch
        if not -90 <= pitch <= 90:
            raise TargetRuntimeError("camera_pitch_invalid", "Requested pitch is outside ±90 degrees.")
        yaw = first.yaw if goal.yaw is None else goal.yaw

        def errors():
            if goal.mode == "relative":
                dyaw = (goal.yaw or 0) - self.total_yaw
            else:
                dyaw = wrap((goal.bearing(self.last) if goal.mode == "point" else yaw) - self.last.yaw)
            return pitch - self.last.pitch, dyaw

        gain_p, gain_y = .40, .75
        baseline_p, baseline_y = first.pitch, self.total_yaw
        sent_p = sent_y = 0.
        previous_best = settled_best = max(map(abs, errors()))
        improved_at = self.clock()
        drift = None
        try:
            while True:
                dp, dy = errors()
                magnitude = max(abs(dp), abs(dy))
                if magnitude <= goal.tolerance and drift is None:
                    drift = self._settle(goal.tolerance)
                    continue
                if drift is not None and magnitude + 2 * drift <= goal.tolerance:
                    return {**self._stats(), "mode": goal.mode, "verified": True,
                            "target_yaw": wrap(self.last.yaw + dy), "target_pitch": pitch,
                            "yaw_error": round(dy, 5), "pitch_error": round(dp, 5),
                            "drift_deg": round(drift, 5), "tolerance": goal.tolerance}
                # A transient sample can pass through the goal and then
                # overshoot. Compare a stationary correction to stationary
                # samples as well so that braking time isn't counted as a stall.
                threshold = min(.025, goal.tolerance * .25)
                if drift is not None and magnitude < settled_best - threshold:
                    previous_best = settled_best = magnitude
                    improved_at = self.clock()
                elif magnitude < previous_best - threshold:
                    previous_best, improved_at = magnitude, self.clock()
                elif self.clock() - improved_at > .95:
                    raise TargetRuntimeError("camera_stalled", "Camera stopped approaching the target.",
                                             {**self._stats(), "yaw_error": dy, "pitch_error": dp})

                # Empirical normal-axis gains are starting estimates only. At
                # most eight samples separate observations. Brake and re-read
                # before a fine correction or a reversal on the dominant axis.
                units = max(abs(dp) / gain_p, abs(dy) / gain_y)
                fine = units <= 4
                count = min(8, max(1, ceil(units * (.95 if fine else .70))))
                divisor = count if fine else count + 1.5
                axes = [max(-1., min(1., diff / (gain * divisor))) for diff, gain in ((dp, gain_p), (dy, gain_y))]
                for _ in range(count):
                    self._send(*axes)
                sent_p += count * axes[0]
                sent_y += count * axes[1]
                drift = None
                self._read()
                remaining_p, remaining_y = errors()
                crossed = (dp * remaining_p < 0 if abs(dp) > abs(dy) else dy * remaining_y < 0)
                if fine or crossed or max(abs(remaining_p) / gain_p, abs(remaining_y) / gain_y) <= 4:
                    drift = self._settle(goal.tolerance)
                    # Calibrate against the completed motion, not against the
                    # first frame, which still includes the camera's smoothing.
                    if abs(sent_p) >= .05 and (self.last.pitch - baseline_p) * sent_p > 0:
                        gain_p = max(.075, min(2., (self.last.pitch - baseline_p) / sent_p))
                    if abs(sent_y) >= .05 and (self.total_yaw - baseline_y) * sent_y > 0:
                        gain_y = max(.1, min(4., (self.total_yaw - baseline_y) / sent_y))
                    baseline_p, baseline_y = self.last.pitch, self.total_yaw
                    sent_p = sent_y = 0.
        finally:
            self._stop()

    def hold(self, pitch, yaw, *, duration_ms, tick_ms):
        """Timed normalized input for Aura look_hold. Never replay delayed ticks."""
        validate_hold(pitch, yaw, duration_ms, tick_ms)
        self.deadline = self.started + duration_ms / 1000 + 2
        first = self._read()
        last_motion = observed_at = self.clock()
        until = observed_at + duration_ms / 1000
        try:
            while self.clock() < until and (pitch or yaw):
                tick = self.clock()
                self._send(pitch, yaw)
                self.io.wait(max(0, min(until, tick + tick_ms / 1000) - self.clock()))
                if self.commands % 8 == 0 or self.clock() - observed_at >= .2:
                    previous = self.last
                    current = self._read()
                    observed_at = self.clock()
                    if abs(wrap(current.yaw - previous.yaw)) + abs(current.pitch - previous.pitch) >= .001:
                        last_motion = observed_at
                    elif observed_at - last_motion > .95:
                        raise TargetRuntimeError("camera_stalled", "No recent camera rotation.", self._stats())
            drift = self._settle(.35)
            if self.commands and abs(self.total_yaw) + abs(self.last.pitch - first.pitch) < .001:
                raise TargetRuntimeError("camera_stalled", "No observed camera rotation.", self._stats())
            return {**self._stats(), "mode": "hold", "verified": True, "drift_deg": drift}
        finally:
            self._stop()
