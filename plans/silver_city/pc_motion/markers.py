"""Phase-synchronized movement model."""

from __future__ import annotations

from dataclasses import dataclass

from .continuity import CommandEnv as Previous, ContinuitySnapshot
from .posture import Phase, rotate, _value
from ..motion.engine import _wrap

MODEL_VERSION = "pc-command-0.2.3"


@dataclass(frozen=True)
class MarkerSnapshot:
    core: ContinuitySnapshot
    transfer_time: float
    flipped: bool


class CommandEnv(Previous):
    """Command-only 1.0.0.28 replay. No live controller or telemetry needed.

    The WalkPivot markers belong to the clip itself. Map the previous gait
    into the walk cycle before choosing a foot. A run request can already be
    acknowledged while the old walk clip still controls displacement.
    The offsets are empirical for Munin on keys at 60 simulated Hz.
    """

    version = MODEL_VERSION

    def _clear(self):
        super()._clear()
        self._transfer = 0.0
        self._flip = False

    def snapshot(self):
        return MarkerSnapshot(super().snapshot(), self._transfer, self._flip)

    def restore(self, x):
        if not isinstance(x, MarkerSnapshot):
            raise ValueError("Missing marker state")
        state = super().restore(x.core)
        self._transfer = x.transfer_time
        self._flip = x.flipped
        return state

    def _stop(self, s):
        old = self.phase
        super()._stop(s)
        if (
            self.character_id != 1001
            or self.transport != "keys"
            or self.foot != "auto"
            or old.gait != "Run"
        ):
            return
        m = self.phases["Moving"]
        # Quantize on the authored sample grid before taking the remainder.
        # Fractional dt jitter must not turn a full footfall into its final key.
        half = round(m["RunSyncMarkerConfig"]["AnimationDuration"] * 30)
        if old.name == "Start":
            origin = m["TimeForRun"] if old.clip == "RunStart" else self._run_in
            if old.stride_time >= origin + 0.05:
                n = (round((old.stride_time - origin) * 60) - 1) % half
                self.phase.elapsed = n / 60 * 0.72

    def _transfer_clock(self, p, dt):
        super()._transfer_clock(p, dt)
        # Releasing a redirected walk clip starts the approach to cruise at
        # the first run marker. A held traversal has a different cadence.
        if (
            self._redirect
            and p.gait == "Walk"
            and p.name == "Pivot"
            and p.elapsed >= p.duration
            and self.phase.name == "Moving"
            and self.schedule.gait == 1
        ):
            moving = self.phases["Moving"]
            sync = moving["RunSyncMarkerConfig"]
            self.phase.gait = "Run"
            self.phase.stride_time = (
                sync["markers"][0]["Time"] + moving["InputPersistTime"]
            )
        if self.phase.name == "Idle" or (
            self.phase.name == "Start" and self.phase is not p
        ):
            self._transfer = 0.0
            self._flip = False
        elif p.gait == "Run" and self.phase.gait == "Walk":
            self._transfer = p.stride_time
            self._flip = p.clip != "RunTurnStart180R"
        if (
            p.name == "Start"
            and p.clip == "RunStart"
            and self.phase.name == "Moving"
            and p.elapsed >= p.duration
        ):
            self.phase.stride_time += self.phases["Moving"]["InputPersistTime"] * 1.5

    def _pivot(self, gait, axis, diff, previous):
        super()._pivot(gait, axis, diff, previous)
        p = self.phase
        if self.character_id != 1001 or self.transport != "keys" or p.gait != "Walk":
            return
        if self._transfer > 0 and p.stride_time > self.phases["Moving"]["TimeForRun"]:
            m = self.phases["Moving"]
            sync = m["RunSyncMarkerConfig"]
            walk = m["WalkSyncMarkerConfig"]["AnimationDuration"]
            # Run uses an offset right marker. Walk ends its cycle on R.
            t = (
                (self._transfer - sync["markers"][0]["Time"])
                / sync["AnimationDuration"]
                * walk
                + p.stride_time
                - m["InputPersistTime"]
                + 1 / 60
            )
            phase = t % walk
            left = phase >= walk / 2
            if (
                self._transfer
                < self.phases["Start"]["RunTurnStart180L"]["schedule"][
                    "OverrideDuration"
                ]
                + m["InputPersistTime"]
                and self._flip
            ):
                left = not left
            key = "WalkPivot" if left else "WalkPivot_R"
            self._enter(
                "Pivot", key, gait, axis, diff % 360 if left else diff % 360 - 360
            )
            p = self.phase
            p.elapsed = phase % (walk / 2) + 1 / 60
            p.delay = 1 / 60
            c = self.table.clips[self.character_id][key]
            p.turn_base = _value(self.table.curves[c["RotationCurve"]]["z"], p.elapsed)

    def _motion(self, s, last, dt):
        p = self.phase
        # Only a new steering request after the transform gate may replace
        # WalkPivot. An earlier redirect keeps the clip and its speed.
        if (
            self.character_id == 1001
            and self.transport == "keys"
            and p.gait == "Walk"
            and p.name == "Pivot"
            and s.gait == 1
            and s.input_gain > 0
            and not self._redirect
            and abs(_wrap(s.input_yaw - p.axis)) > 30
        ):
            gate = self.phases["Pivot"][p.clip]["schedule"]["OverrideTransformInTime"]
            if p.elapsed + dt * 0.5 >= gate:
                self.phase = Phase("Moving", gait="Run")
        super()._motion(s, last, dt)

    def _translate_clip(self, p, s, last, dt):
        super()._translate_clip(p, s, last, dt)
        q = self.phase if self.phase.name == "Pivot" else p
        if self.character_id != 1001 or self.transport != "keys":
            return
        if (
            q.name != "Pivot"
            or q.gait != "Walk"
            or self.phase.name == "Stop"
            or (self.phase is not q and q.elapsed < q.duration)
        ):
            return
        if q is not p or (not self._transfer and not self._redirect):
            return
        t = max(0, q.elapsed - dt)
        clip = self.table.clips[self.character_id][q.clip]
        track = self.table.curves[clip["TranslationCurve"]]
        v = _value(track["y"], t)
        right = _value(track["x"], t) * (1 if q.mirrored else -1)
        if self._redirect:
            # Rotate the velocity with the new body heading even for clips
            # entered at a nonzero marker. The previous axis is now stale.
            s.vx, s.vy = rotate(v, right, last.character_yaw)
        else:
            rot = self.table.curves[clip["RotationCurve"]]["z"]

            def yaw(at):
                alpha = max(
                    0, (_value(rot, at) - q.turn_base) / max(1e-6, 1 - q.turn_base)
                )
                return _wrap(s.input_yaw + q.turn * (1 - alpha))

            s.character_yaw = yaw(t)
            s.vx, s.vy = rotate(v, right, yaw(t - 1 / 60))
