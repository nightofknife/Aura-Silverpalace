"""Offline PC decision adapter. No sampling, device I/O or client interaction."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite

from ..motion import GAITS
from ..motion._native import Action
from ..motion.engine import _wrap
from .posture import PostureEnv, PostureSnapshot, _value

MODEL_VERSION = "pc-command-0.2.0"


@dataclass
class Schedule:
    gait: int
    pending: int = -1
    elapsed: float = 0.0
    locked: float = 0.0
    turn_memory: float = 0.0


@dataclass(frozen=True)
class CommandSnapshot:
    core: PostureSnapshot
    schedule: Schedule
    model: str


class CommandEnv(PostureEnv):
    """Drive the posture model with gait *requests*, not observed speeds.

    Use advance(command,dt) for 20 Hz key decisions, or step with the same
    signature as MotionEnv when the camera command is already in degrees.
    """

    pivot_threshold = 130.0
    version = MODEL_VERSION

    def reset(self, *args, **kwargs):
        s = super().reset(*args, **kwargs)
        self.schedule = Schedule(int(s.gait))
        return s

    def switch(self, character):
        s = super().switch(character)
        self.schedule = Schedule(int(s.gait))
        return s

    def snapshot(self):
        return CommandSnapshot(super().snapshot(), replace(self.schedule), self.version)

    def restore(self, snapshot):
        if not isinstance(snapshot, CommandSnapshot) or snapshot.model != self.version:
            raise ValueError("Command snapshot mismatch")
        s = super().restore(snapshot.core)
        self.schedule = replace(snapshot.schedule)
        return s

    def advance(self, command, dt, *, record=False):
        if not isfinite(dt) or not 0.000001 <= dt <= 0.25:
            raise ValueError("Expected the actual interval in seconds up to 250 ms")
        if command.get("look_pitch") or command.get("jump_id") is not None:
            raise ValueError("Pitch and jump are outside the calibrated PC key model")
        g = command.get("gait", "keep")
        if g not in ("run", "walk", "keep"):
            raise ValueError("Unknown gait request")
        mode = (
            "Sprint"
            if command.get("sprint")
            else (g.capitalize() if g != "keep" else GAITS[min(1, self.schedule.gait)])
        )
        tick = round(dt * self.hz) / self.hz
        if tick and abs(dt - tick) < 1.01e-6:
            dt = tick
        return self.step(
            command.get("forward", 0.0),
            command.get("right", 0.0),
            gait=mode,
            camera_dx=0.75 * command.get("look_yaw", 0.0),
            duration=dt,
            record=record,
        )

    def _pivot(self, gait, axis, diff, previous):
        if gait == "Walk" and self.schedule.pending == 1:
            gait = "Run"
        if gait != "Walk":
            return super()._pivot(gait, axis, diff, previous)
        sync = self.phases["Moving"]["WalkSyncMarkerConfig"]
        age = self.phase.stride_time % sync["AnimationDuration"]
        second = age >= sync["AnimationDuration"] * 0.5
        key = "WalkPivot" if second else "WalkPivot_R"
        self._enter("Pivot", key, gait, axis, diff, (diff < 0) == second)
        p = self.phase
        p.delay = 1 / 60
        clip = self.phases["Pivot"][key]
        if second and len(clip.get("markers", [])) >= 2 and clip.get("RotationCurve"):
            # Enter the other half of the gait cycle without a body-yaw jump.
            p.elapsed = clip["markers"][1]["Time"]
            p.turn_base = _value(
                self.table.curves[clip["RotationCurve"]]["z"], p.elapsed
            )

    def _free_turn(self, gait, phase):
        return self.schedule.locked <= 0 and gait == "Run"

    def _stop(self, s):
        prev = self.phase
        super()._stop(s)
        stop = self.phase
        if self.character != "Munin" or self.transport != "keys":
            return
        if prev.name == "Pivot" and prev.gait == "Run":
            # Count only time beyond the pivot's authored transform gate.
            sched = self.phases["Pivot"][prev.clip]["schedule"]
            after = prev.elapsed - sched["OverrideTransformInTime"]
            stop.elapsed = max(0.0, min(0.22, after * 0.85))
        elif prev.gait == "Run" and prev.name == "Start":
            gate = self.phases["Start"][prev.clip]["schedule"][
                "OverrideTransformOutTime"
            ]
            if prev.elapsed > gate:
                stop.elapsed = min(0.21, max(0.025, (prev.elapsed - gate) * 0.9))
            elif prev.elapsed < 0.38:
                stop.elapsed = 0.05
        elif (
            prev.gait == "Run"
            and prev.name == "Moving"
            and self.schedule.turn_memory > 0
        ):
            if (
                self.schedule.locked <= 0
                and s.speed >= 0.94 * self._config.modes[1].speed
            ):
                stop.delay = self.phases["Moving"]["InputPersistTime"] * 0.83
                stop.elapsed = 0.0
            elif self.schedule.locked > 0:
                stop.elapsed = 0.20
        elif prev.gait == "Walk" and prev.name == "Start":
            if "180" in prev.clip and prev.elapsed < 0.85:
                stop.axis = prev.axis
                if prev.clip.endswith("R"):
                    stop.clip = "WalkStopLU"
                    stop.elapsed = 0.28
                else:
                    stop.clip = "WalkStopRU"
                    stop.elapsed = 0.40
                stop.duration = self.phases["Stop"][stop.clip]["schedule"][
                    "OverrideDuration"
                ]
            elif prev.clip == "WalkStart" and prev.elapsed > 0.55:
                stop.elapsed = min(0.55, prev.elapsed * 0.61)
        self.schedule.turn_memory = 0.0

    def _motion(self, s, last, dt):
        old = self.phase
        self.schedule.turn_memory = max(0.0, self.schedule.turn_memory - dt)
        if (
            s.input_gain
            and last.input_gain
            and abs(_wrap(s.input_yaw - last.input_yaw)) >= 30
        ):
            self.schedule.turn_memory = (
                2 * self.phases["Moving"]["RunSyncMarkerConfig"]["AnimationDuration"]
            )
        if old.name == "Start" and not s.input_gain and self.transport == "keys":
            gate = self.phases["Start"][old.clip]["schedule"]["OverrideTransformInTime"]
            if "WalkTurnStart180" in old.clip:
                gate = max(gate, 0.69)
            if old.elapsed + dt * 0.5 < gate:
                # A quick release need not interrupt the initial pivot immediately.
                s.input_yaw = old.axis
                s.input_gain = 1.0
                s.gait = GAITS.index(old.gait)
                super()._motion(s, last, dt)
                s.input_gain = 0
                s.gait = self.schedule.gait
                return
        if (
            old.name == "Pivot"
            and s.input_gain
            and abs(_wrap(s.input_yaw - old.axis)) <= 30
        ):
            # Observed cap may change before an ongoing pivot finishes.
            s.gait = GAITS.index(old.gait)
        if (
            old.name == "Moving"
            and old.gait == "Run"
            and not old.free_turn
            and self.schedule.locked <= dt
            and old.stride_time > 0
        ):
            old.free_turn = True
            old.delay = 0.0
        super()._motion(s, last, dt)
        if (
            old.gait == "Walk"
            and self.schedule.gait == 1
            and self.phase.name == "Moving"
        ):
            self.phase.free_turn = True
            self.phase.delay = 0.0
        if self.phase.name == "Start" and self.phase is not old:
            self.schedule.locked = self.phase.duration
            self.schedule.turn_memory = 0.0
        self.schedule.locked = max(0.0, self.schedule.locked - dt)
        s.gait = self.schedule.gait

    def _advance(self, action, dt, count, record):
        result = []
        sch = self.schedule
        want = int(action.gait)
        mov = self.phases["Moving"]
        for _ in range(count):
            if want == sch.gait:
                sch.pending = -1
            else:
                if sch.pending != want:
                    sch.pending = want
                    sch.elapsed = 0.0
                wait = (
                    mov["SprintStartMinDuration"]
                    if want == 2
                    else (mov["GaitPendingDuration"] if want == 0 else 1 / 60)
                )
                if sch.elapsed + dt * 0.5 >= wait:
                    sch.gait = want
                    sch.pending = -1
                sch.elapsed += dt
            effective = Action.from_buffer_copy(action)
            effective.gait = sch.gait
            rows = super()._advance(effective, dt, 1, record)
            if record:
                result.extend(rows)
        return result
