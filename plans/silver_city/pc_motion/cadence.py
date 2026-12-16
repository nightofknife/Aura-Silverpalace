"""Cadence-aware keyboard simulation. Keep the 0.2.0 adapter intact as a control."""

from __future__ import annotations

from dataclasses import dataclass

from ..motion._native import Action
from .command import CommandEnv as Baseline, CommandSnapshot
from .posture import PostureEnv

MODEL_VERSION = "pc-command-0.2.1"


@dataclass(frozen=True)
class CadenceSnapshot:
    previous: CommandSnapshot
    sprint_time: float
    run_in: float
    walk_turn_duration: float
    rolling: bool


class CommandEnv(Baseline):
    """Use marker phase to enter a brake clip and account for a rolling Shift request.

    Phase is latent. Cold-start velocity alone is not enough to reconstruct it.
    All times use simulation seconds and are independent of the number of decisions.
    """

    version = MODEL_VERSION

    def _clear(self):
        self._sprint_time = 0.0
        self._run_in = 0.0
        self._walk_turn_duration = 0.0
        self._rolling = False

    def reset(self, *a, **kw):
        self._clear()
        state = super().reset(*a, **kw)
        if state.gait == 2 and state.speed >= 0.8 * self._config.modes[2].speed:
            self._sprint_time = self.phases["Moving"]["SprintStartMinDuration"]
        return state

    def switch(self, character):
        self._clear()
        return super().switch(character)

    def snapshot(self):
        return CadenceSnapshot(
            super().snapshot(),
            self._sprint_time,
            self._run_in,
            self._walk_turn_duration,
            self._rolling,
        )

    def restore(self, x):
        if not isinstance(x, CadenceSnapshot):
            raise ValueError("Missing stride state")
        state = super().restore(x.previous)
        self._sprint_time, self._run_in, self._walk_turn_duration, self._rolling = (
            x.sprint_time,
            x.run_in,
            x.walk_turn_duration,
            x.rolling,
        )
        return state

    def _motion(self, s, last, dt):
        p = self.phase
        super()._motion(s, last, dt)
        if p is not self.phase and self.phase.name == "Start":
            clip = self.phases["Start"][self.phase.clip]
            self._run_in = clip["schedule"]["OverrideTransformInTime"]
            self._walk_turn_duration = (
                self.phase.duration
                if self.phase.clip.startswith("WalkTurnStart")
                else 0.0
            )

    def _stop(self, s):
        prev = self.phase
        super()._stop(s)
        if self.character != "Munin" or self.transport != "keys" or self.foot != "auto":
            return
        stop = self.phase
        if prev.gait == "Walk":
            if prev.clip == "WalkStart" and prev.elapsed >= 1.0:
                stop.clip = "WalkStopLU"
                stop.duration = self.phases["Stop"][stop.clip]["schedule"][
                    "OverrideDuration"
                ]
                stop.elapsed = min(0.28, 0.15 + prev.elapsed - 1.0)
            elif prev.name == "Moving" and self._walk_turn_duration > 0:
                # Walk markers are half a second apart. Seed the first cycle
                # after turning from rest at the authored transition boundary.
                if 0 <= prev.stride_time - self._walk_turn_duration < 0.12:
                    stop.clip = "WalkStopLU"
                    stop.duration = self.phases["Stop"][stop.clip]["schedule"][
                        "OverrideDuration"
                    ]
                    stop.elapsed = prev.stride_time - self._walk_turn_duration
            return
        if prev.gait != "Run" or prev.stride_time <= 0:
            return
        moving = self.phases["Moving"]
        stop.delay = 0.0
        gait = moving["RunSyncMarkerConfig"]
        half = gait["AnimationDuration"] / 2
        if prev.name == "Pivot":
            gate = self.phases["Pivot"][prev.clip]["schedule"][
                "OverrideTransformInTime"
            ]
            phase = (prev.elapsed - gate) % half
            stop.elapsed = 0.025 + phase * 0.73
            return
        if prev.name == "Start" or self.schedule.locked > 0:
            if prev.stride_time < self._run_in + 0.05:
                stop.elapsed = 0.05
            else:
                stop.elapsed = 0.017 + ((prev.stride_time - self._run_in) % half) * 0.72
            return
        # Map elapsed stride to the most recent planted foot and the first
        # marker span on its corresponding stop clip. The phase lead and
        # carry-through are empirical. No future speed or position is used.
        t = round(prev.stride_time * 60) / 60 + 1 / 60
        period = gait["AnimationDuration"]
        start, foot = min(
            ((t - round(m["Time"] * 60) / 60 + 1e-6) % period, m["MarkerName"])
            for m in gait["markers"]
        )
        key = "RunStop" + ("LU" if foot == "R" else "RU")
        item = self.phases["Stop"][key]
        stop.clip = key
        stop.duration = item["schedule"]["OverrideDuration"]
        stop.elapsed = start / half * item["markers"][1]["Time"]
        stop.delay = max(0.0, moving["InputPersistTime"] - 1 / 60)

    def _advance(self, action, dt, count, record):
        rows = []
        wanted = int(action.gait)
        sch = self.schedule
        moving = self.phases["Moving"]
        for _ in range(count):
            if wanted == sch.gait:
                sch.pending = -1
            else:
                if sch.pending != wanted:
                    sch.pending = wanted
                    sch.elapsed = 0.0
                    if wanted == 2:
                        self._rolling = (
                            self._state.speed >= 0.8 * self._config.modes[1].speed
                        )
                if wanted == 2:
                    wait = (
                        moving["TimeForRun"]
                        if self._rolling
                        else moving["SprintStartMinDuration"]
                    )
                elif sch.gait == 2:
                    wait = moving["GaitPendingDuration"]
                    if self._sprint_time < moving["SprintStartMinDuration"]:
                        sch.elapsed = 0.0
                else:
                    wait = moving["GaitPendingDuration"] if wanted == 0 else 1 / 60
                if sch.elapsed + dt * 0.5 >= wait:
                    sch.gait = wanted
                    sch.pending = -1
                sch.elapsed += dt
            effective = Action.from_buffer_copy(action)
            effective.gait = sch.gait
            self._sprint_time = self._sprint_time + dt if sch.gait == 2 else 0.0
            res = PostureEnv._advance(self, effective, dt, 1, record)
            if record:
                rows.extend(res)
        return rows
