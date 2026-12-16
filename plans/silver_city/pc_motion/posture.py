"""Optional PC posture dynamics driven by the local numerical curve export.

The four clip groups, schedules and samples come from PCReference. How the game
chooses a clip, advances its clock and combines it with locomotion is a hypothesis.
This is offline simulation only. No skeletal assets, game access or live controls.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from functools import lru_cache
from math import atan2, cos, degrees, hypot, isfinite, radians, sin

from ..motion import GAITS, MotionEnv
from ..motion.engine import Snapshot, _wrap
from .profile import PCReference
from .velocity import read_curves, role_clips, sample


@dataclass
class Phase:
    name: str = "Idle"
    clip: str = ""
    elapsed: float = 0.0
    duration: float = 0.0
    axis: float = 0.0
    turn: float = 0.0
    mirrored: bool = False
    stride_time: float = 0.0
    gait: str = "Run"
    delay: float = 0.0
    free_turn: bool = False
    turn_base: float = 0.0


@dataclass(frozen=True)
class PostureSnapshot:
    physics: Snapshot
    phase: Phase
    vector_id: str
    foot: str
    transport: str


class PostureTable:
    """One validated immutable source for multiple actors and forecast branches."""

    def __init__(self, reference=None):
        self.reference = reference or PCReference()
        self.curves = read_curves(self.reference)
        self.clips = {
            pid: {key: clip for _, key, clip in role_clips(role)}
            for pid, role in self.reference.roles.items()
        }
        self.vector_id = self.reference.data["vector_sha256"]


@lru_cache(maxsize=1)
def default_table():
    return PostureTable()


def _value(track, t):
    return sample(track, max(track[0][0], min(track[-1][0], t)))


def rotate(x, y, yaw):
    c, s = cos(radians(yaw)), sin(radians(yaw))
    return x * c - y * s, y * c + x * s


class PostureEnv(MotionEnv):
    """MotionEnv-compatible playback with optional explicit left/right stop branch.

    Inputs use the same convention as MotionEnv. XY and velocity are in cm and
    cm/s. A reset with initial velocity starts in Moving. For a known incoming
    stride pass stride_time (seconds) or select the stop branch via foot.
    """

    def __init__(
        self,
        character="Munin",
        *,
        hz=60,
        table=None,
        foot="auto",
        transport="keys",
        **settings,
    ):
        if foot not in ("auto", "LU", "RU"):
            raise ValueError("foot must be auto, LU or RU")
        self.foot = foot
        self.transport = transport
        self.table = table or default_table()
        ref = self.table.reference
        self.phase = Phase()
        super().__init__(
            character,
            hz=hz,
            settings=ref.settings(character, **settings),
            catalog=ref.catalog,
        )

    @property
    def transport(self):
        return self._transport

    @transport.setter
    def transport(self, value):
        """Set before a held command. A release keeps the preceding input path."""
        if value not in ("keys", "axis"):
            raise ValueError("transport must be keys or axis")
        self._transport = value

    @property
    def state(self):
        s = super().state
        s.phase = self.phase.name
        s.clip = self.phase.clip
        s.clip_time = self.phase.elapsed
        return s

    def reset(self, character=None, *, stride_time=0.0, **kwargs):
        if not isfinite(stride_time) or stride_time < 0:
            raise ValueError("Expected nonnegative stride time")
        s = super().reset(character, **kwargs)
        self.phase = Phase(
            "Moving" if s.moving else "Idle",
            gait=GAITS[int(s.gait)],
            stride_time=stride_time,
        )
        return self.state

    def switch(self, character):
        super().switch(character)
        self.phase = Phase(
            "Moving" if self._state.moving else "Idle",
            gait=GAITS[int(self._state.gait)],
        )
        return self.state

    def snapshot(self):
        return PostureSnapshot(
            super().snapshot(),
            copy(self.phase),
            self.table.vector_id,
            self.foot,
            self.transport,
        )

    def restore(self, snapshot):
        if not isinstance(snapshot, PostureSnapshot) or (
            snapshot.vector_id != self.table.vector_id or snapshot.foot != self.foot
        ):
            raise ValueError("Incompatible posture data or stop branch")
        super().restore(snapshot.physics)
        self.transport = snapshot.transport
        self.phase = copy(snapshot.phase)
        return self.state

    @property
    def phases(self):
        return self.table.reference.roles[self.character_id]["velocity"]["phases"]

    def _start(self, gait, axis, yaw):
        cfg = self.phases["Start"]
        diff = _wrap(yaw - axis)
        side = "L" if diff > 0 else "R"
        key = "Walk" if gait == "Walk" else "Run"
        if abs(diff) >= (
            cfg["WalkTurnStart180Threshold"]
            if key == "Walk"
            else cfg["BwdStartThreshold"]
        ):
            key += "TurnStart180" + side
        elif key == "Run" and abs(diff) >= cfg["FwdStartThreshold"]:
            key += "TurnStart90" + side
        else:
            key += "Start"
        self._enter("Start", key, gait, axis, diff)

    def _enter(self, phase, key, gait, axis, turn=0.0, mirror=False):
        item = self.table.clips[self.character_id][key]
        schedule = item["schedule"]
        duration = schedule["OverrideDuration"] if schedule["bOverrideDuration"] else 0
        if duration <= 0:
            duration = self.table.curves[item["TranslationCurve"]]["y"][-1][0]
        self.phase = Phase(
            phase,
            key,
            duration=duration,
            axis=axis,
            turn=turn,
            mirrored=mirror,
            stride_time=self.phase.stride_time,
            gait=gait,
        )

    def _stop(self, s):
        p = self.phase
        gait = p.gait
        if gait == "Sprint":
            key = "SprintStop"
        else:
            foot = self.foot
            if foot == "auto":
                sync = self.phases["Moving"][gait + "SyncMarkerConfig"]
                period = sync["AnimationDuration"]
                t = p.stride_time % period
                marks = sync.get("markers", [])
                marker = (
                    min(marks, key=lambda m: (m["Time"] - t) % period)
                    if marks
                    else None
                )
                foot = "LU" if marker and marker["MarkerName"] == "L" else "RU"
            key = gait + "Stop" + foot
        axis = degrees(atan2(s.vy, s.vx)) if s.speed > 1 else s.character_yaw
        self._enter("Stop", key, gait, axis)
        # Input persistence and foot phase are unknown at a cold reset.
        # These offsets approximate the sampled part of a stop, not an input timeout.
        # Munin proxy: two walk speed bands and distinct leading portions
        # of the two foot curves. These offsets are empirical (PC .26 train).
        if gait == "Walk":
            fast = s.speed >= 0.9 * self._config.modes[0].speed
            self.phase.elapsed = (
                (0.35 if fast else 0.20)
                if key.endswith("LU")
                else (0.13 if fast else 0.02)
            )
        elif gait == "Run":
            self.phase.elapsed = (
                0.15 if self.transport == "axis" and self.character == "Munin" else 0.08
            )
        else:
            self.phase.delay = 0.115

    pivot_threshold = 120.0

    def _pivot(self, gait, axis, diff, previous):
        key = gait + "Pivot"
        if gait == "Walk" and diff < 0:
            key += "_R"
        self._enter("Pivot", key, gait, axis, diff, gait != "Walk" and diff < 0)
        self.phase.delay = 1 / 60

    def _free_turn(self, gait, phase):
        start = self.phases["Start"]["RunStart"]["schedule"]
        return (
            gait == "Run"
            and phase.stride_time
            >= start["OverrideDuration"] + self.phases["Moving"]["InputPersistTime"]
        )

    def _motion(self, s, last, dt):
        p = self.phase
        axis, gait = s.input_yaw, GAITS[int(s.gait)]
        active = s.input_gain > 0
        if not active:
            if p.name == "Idle":
                return
            if p.name != "Stop":
                self._stop(last)
        elif p.name == "Idle" or (p.name == "Stop" and last.speed < 10):
            self._start(gait, axis, last.character_yaw)
        else:
            diff = _wrap(last.character_yaw - axis)
            if p.name == "Stop" or gait != p.gait:
                self.phase = Phase("Moving", gait=gait)
            elif p.name in ("Start", "Pivot") and abs(_wrap(axis - p.axis)) > 30:
                self.phase = Phase("Moving", gait=gait, stride_time=p.stride_time)
            # The 60 deg minimum is not itself the inverse-direction condition.
            if (
                self.phase.name == "Moving"
                and last.speed >= 80
                and abs(diff)
                >= max(self.pivot_threshold, self.phases["Pivot"]["MinPivotAngle"])
            ):
                self._pivot(gait, axis, diff, p)
        p = self.phase
        if active:
            p.stride_time += dt
        if p.name == "Moving":
            if abs(_wrap(axis - last.input_yaw)) >= 30 and last.speed > 80:
                # After the start schedule, velocity may lead body yaw. Use
                # the native friction turn instead of locking velocity to facing.
                p.free_turn = self._free_turn(gait, p)
                p.delay = (1 if p.free_turn else 2) / 60
            if p.delay > 1e-8:
                p.delay -= dt
                s.character_yaw = last.character_yaw
                s.vx, s.vy = last.vx, last.vy
                return
            if p.free_turn:
                return
            mode = self._config.modes[int(s.gait)]
            cap = s.input_gain * mode.speed
            speed = max(
                s.speed, min(cap, last.speed + mode.acceleration * s.input_gain * dt)
            )
            # Use the midpoint heading for curved travel.
            facing = last.character_yaw + 0.5 * _wrap(
                s.character_yaw - last.character_yaw
            )
            s.vx, s.vy = rotate(speed, 0, facing)
            return
        if p.delay > 0:
            p.delay -= dt
            s.character_yaw = last.character_yaw
            s.vx, s.vy = last.vx, last.vy
            return
        clip = self.table.clips[self.character_id][p.clip]
        t = p.elapsed + dt * 0.5
        p.elapsed += dt
        track = self.table.curves[clip["TranslationCurve"]]
        forward, right = _value(track["y"], t), -_value(track["x"], t)
        if p.mirrored:
            right = -right
        if p.name == "Stop":
            s.character_yaw = last.character_yaw
            if p.elapsed >= p.duration:
                self.phase = Phase(gait=gait)
                forward = right = 0
            s.vx, s.vy = rotate(forward, right, p.axis)
            return
        turn = self.table.curves.get(clip.get("RotationCurve"))
        if turn:
            alpha = min(1.0, max(0.0, _value(turn["z"], t)))
            if p.turn_base:
                alpha = max(0.0, (alpha - p.turn_base) / max(1e-6, 1 - p.turn_base))
            s.character_yaw = _wrap(axis + p.turn * (1 - alpha))
        s.vx, s.vy = rotate(forward, right, s.character_yaw)
        if p.elapsed >= p.duration:
            self.phase = Phase("Moving", gait=gait, stride_time=p.stride_time)

    def _advance(self, action, dt, count, record):
        states = []
        for _ in range(count):
            last = super().state
            # Reuse the native input, gait caps, camera and turn-rate integration.
            # Replace only the planar body update and derived kinematics.
            super()._advance(action, dt, 1, False)
            s = self._state
            self._motion(s, last, dt)
            # The PC custom-axis backend only sustains part of the gait cap.
            # Training-only cruise medians for the measured actor, modelled as
            # average velocity, not as a known sequence of engine input ticks.
            if (
                self.character == "Munin"
                and self.transport == "axis"
                and s.input_gain >= 0.8
                and self.phase.name in ("Moving", "Start")
            ):
                calibration = {"Walk": (0.5, 88.078), "Run": (0.4, 240.439)}
                band = calibration.get(self.phase.gait)
                if band and self.phase.stride_time > band[0]:
                    s.vx, s.vy = rotate(band[1], 0, s.character_yaw)
            s.speed = hypot(s.vx, s.vy)
            s.x, s.y = last.x + s.vx * dt, last.y + s.vy * dt
            s.ax, s.ay = (s.vx - last.vx) / dt, (s.vy - last.vy) / dt
            s.distance = last.distance + s.speed * dt
            s.turn_rate = _wrap(s.character_yaw - last.character_yaw) / dt
            s.brake = float(self.phase.name == "Stop" or s.brake)
            if record:
                states.append(self.state)
        return states
