"""Continuous PC keyboard replay with interruptible starts, pivots and stops."""

from __future__ import annotations

from dataclasses import dataclass

from .cadence import CommandEnv as CadenceEnv, CadenceSnapshot
from .posture import Phase, _value, rotate
from ..motion.engine import _wrap

MODEL_VERSION = "pc-command-0.2.2"


@dataclass(frozen=True)
class ContinuitySnapshot:
    core: CadenceSnapshot
    brake_lock: float
    left: bool
    redirect: bool


class CommandEnv(CadenceEnv):
    """PC .28 key decisions, using the measured Munin speed profile.

    Start / pivot translation is paired with the preceding authored rotation
    sample. Gait changes preserve the marker cycle. The phase offsets, pivot
    band and input locks below are estimates from the released experiments.
    The only observed state is the optional reset seed. Other characters and
    axis transport keep the frozen 0.2.1 behaviour.
    """

    version = MODEL_VERSION

    def _clear(self):
        super()._clear()
        self._brake_lock = 0.0
        self._left = False
        self._redirect = False

    def snapshot(self):
        return ContinuitySnapshot(
            super().snapshot(), self._brake_lock, self._left, self._redirect
        )

    def restore(self, x):
        if not isinstance(x, ContinuitySnapshot):
            raise ValueError("Missing transition state")
        state = super().restore(x.core)
        self._brake_lock, self._left, self._redirect = x.brake_lock, x.left, x.redirect
        return state

    def _stop(self, s):
        old = self.phase
        super()._stop(s)
        p = self.phase
        if self.character_id != 1001 or self.transport != "keys" or self.foot != "auto":
            return
        self._brake_lock = (
            p.delay + self.phases["Stop"][p.clip]["schedule"]["OverrideTransformInTime"]
        )
        # A key pressed during the stop blend must wait for the release gate.
        # The initial persistence delay only applies to a moving stride.
        if old.gait == "Run" and old.name == "Start":
            moving = self.phases["Moving"]
            origin = moving["TimeForRun"] if old.clip == "RunStart" else self._run_in
            half = moving["RunSyncMarkerConfig"]["AnimationDuration"] / 2
            if old.stride_time >= origin + 0.05:
                p.elapsed = ((old.stride_time - origin - 2 / 60) % half) * 0.72
            p.delay = 1 / 60
        if old.gait == "Run" and old.name == "Pivot":
            schedule = self.phases["Pivot"][old.clip]["schedule"]
            half = self.phases["Moving"]["RunSyncMarkerConfig"]["AnimationDuration"] / 2
            t = (old.elapsed - schedule["OverrideTransformOutTime"] - 1 / 60) % half
            p.elapsed = t / half * self.phases["Stop"][p.clip]["markers"][1]["Time"]
            p.delay = 1 / 60

    def _pivot(self, gait, axis, diff, previous):
        super()._pivot(gait, axis, diff, previous)
        self._redirect = False
        if self.character_id != 1001 or self.transport != "keys":
            return
        p = self.phase
        if p.gait == "Run":
            # The measured RunPivot follows the decreasing-yaw branch even
            # when the shorter arc to the input would have turned right.
            p.turn = diff % 360
            p.mirrored = False
        elif p.gait == "Walk":
            moving = self.phases["Moving"]
            duration = moving["WalkSyncMarkerConfig"]["AnimationDuration"]
            t = p.stride_time % duration
            if t >= duration - moving["InputPersistTime"]:
                key = "WalkPivot" if self._left else "WalkPivot_R"
                self._enter(
                    "Pivot",
                    key,
                    gait,
                    axis,
                    diff % 360 if self._left else diff % 360 - 360,
                )
                self.phase.elapsed = max(0, t - duration + moving["InputPersistTime"])
                self.phase.delay = 1 / 60

    def _motion(self, s, last, dt):
        self.pivot_threshold = 130.0
        if self.character_id != 1001 or self.transport != "keys":
            return super()._motion(s, last, dt)
        p = self.phase
        active = s.input_gain > 0
        axis = s.input_yaw
        diff = abs(_wrap(last.character_yaw - axis))
        if p.gait == "Run" and s.gait == 0:
            sync = self.phases["Moving"]["RunSyncMarkerConfig"]
            period = sync["AnimationDuration"]
            self._left = (
                min(
                    sync["markers"], key=lambda m: (p.stride_time - m["Time"]) % period
                )["MarkerName"]
                == "L"
            )
        restart = (
            p.name == "Stop"
            and active
            and p.gait == "Run"
            and s.gait == 1
            and diff < self.phases["Start"]["FwdStartThreshold"]
        )
        if restart and self._brake_lock <= dt * 0.5:
            self.phase = Phase()
            restart = False
        prior = self._redirect
        if p.name == "Pivot" and active and abs(_wrap(axis - p.axis)) > 30:
            if p.gait == "Walk" or last.speed < 80:
                self._redirect = True
        if p.name != "Pivot":
            self._redirect = False
        # In a fast chained turn, a recent camera command can shift the
        # sampled angle a frame relative to the movement decision.
        if s.gait == 1 and last.speed >= 400:
            self.pivot_threshold = 129.0 if last.yaw_idle < 0.2 else 132.0
        if restart:
            gain = s.input_gain
            s.input_gain = 0
            super()._motion(s, last, dt)
            s.input_gain = gain
        elif self._redirect and active:
            body = s.character_yaw if prior else last.character_yaw
            s.input_yaw = p.axis
            super()._motion(s, last, dt)
            s.input_yaw = axis
            s.character_yaw = body
        else:
            super()._motion(s, last, dt)
        self._transfer_clock(p, dt)
        self._translate_clip(p, s, last, dt)

    def _transfer_clock(self, p, dt):
        """Carry the old marker time across the motion boundary."""
        if (
            self.phase.name == "Moving"
            and self.phase.gait == "Run"
            and p.name == "Moving"
            and p.gait != "Run"
        ):
            m = self.phases["Moving"]
            sync = m["RunSyncMarkerConfig"]
            if p.gait == "Sprint":
                carry = (
                    max(
                        0,
                        p.stride_time
                        - m["SprintStartMinDuration"]
                        - m["InputPersistTime"],
                    )
                    * sync["AnimationDuration"]
                    / m["SprintSyncMarkerConfig"]["AnimationDuration"]
                )
            else:
                source = m["WalkSyncMarkerConfig"]
                carry = (
                    (p.stride_time % source["AnimationDuration"])
                    * sync["AnimationDuration"]
                    / source["AnimationDuration"]
                    + sync["markers"][0]["Time"]
                    - 1 / 60
                )
            self.phase.stride_time += (carry - 1 / 60) % sync["AnimationDuration"]
        if (
            self.phase.name == "Moving"
            and p.name == "Pivot"
            and p.gait == "Run"
            and p.elapsed >= p.duration
        ):
            self.phase.stride_time = (
                p.elapsed - self.phases["Moving"]["InputPersistTime"]
            )
        if self.phase.name == "Stop":
            self._brake_lock = max(0, self._brake_lock - dt)

    def _translate_clip(self, p, s, last, dt):
        # Authored translation uses the direction at the previous 60 Hz key.
        # This 1/60 s lag stays constant for a fractional last physics tick.
        q = self.phase if self.phase.name in ("Start", "Pivot") else p
        if (
            q.name not in ("Start", "Pivot")
            or q.turn_base
            or q.elapsed < dt - 1e-9
            or self.phase.name == "Stop"
        ):
            return
        if self.phase is not q and q.elapsed < q.duration:
            return
        item = self.table.clips[self.character_id][q.clip]
        curve = self.table.curves.get(item.get("RotationCurve"))
        if not curve:
            return
        t = max(0, q.elapsed - dt)
        track = self.table.curves[item["TranslationCurve"]]
        v = _value(track["y"], t)
        right = _value(track["x"], t) * (1 if q.mirrored else -1)
        if self._redirect:
            heading = last.character_yaw
        else:

            def yaw(at):
                return _wrap(
                    s.input_yaw + q.turn * (1 - min(1, max(0, _value(curve["z"], at))))
                )

            s.character_yaw = yaw(t)
            heading = yaw(t - 1 / 60)
        s.vx, s.vy = rotate(v, right, heading)
