"""Opt-in PC camera commands on top of the frozen 0.2.3 motion model.

No controller, bridge or sampling code. The pure recording header decoder
is shared with the PC drive to keep the profile and units in sync.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, isfinite
from numbers import Real

from ..motion._native import Action
from ..motion.engine import _wrap
from ..src.services.drive_look import (
    LEGACY_PROFILE,
    LOOK_GRID,
    PROFILE,
    look_profile,
    recording_gain,
)
from .markers import CommandEnv as MovementEnv, MarkerSnapshot

MODEL_VERSION = "pc-look-0.3.1"
LEGACY_MODEL_VERSION = "pc-look-0.3.0"
YAW_DEGREES = 0.75
PITCH_DEGREES = 0.40
GRID = LOOK_GRID


def _number(value, limit, name):
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not isfinite(value)
        or abs(value) > limit
    ):
        raise ValueError(f"{name} must be finite and within ±{limit}")
    return float(value)


def detent(value):
    """Validate the 201 allowed levels without rounding arbitrary commands."""
    value = _number(value, 1, "look")
    step = round(value * GRID)
    if abs(value - step / GRID) > 1e-7:
        raise ValueError(f"drive expects look increments of {1 / GRID:g}")
    return step / GRID


@dataclass(frozen=True)
class CameraProfile:
    control_hz: int
    gain: float
    input_units: str
    response: str
    delay_s: float
    lag_rate_s: float


@dataclass(frozen=True)
class LookSnapshot:
    core: MarkerSnapshot
    profile: CameraProfile
    pending: tuple[tuple[float, float, float], ...]
    yaw_lag: float
    pitch_lag: float


class CommandEnv(MovementEnv):
    """An offline PC key model with independent yaw / pitch decision pulses.

    drive accepts a gait and two normalized axes on the 0.01 grid. advance
    accepts recorded commands and preserves fractional axes of older logs.
    Input units only affect advance. Degrees in step remain physical degrees.
    In lagged mode control angles drive movement and camera angles describe
    the smoothed observation. Immediate mode retains the original integration.
    """

    version = MODEL_VERSION

    def __init__(
        self,
        character="Munin",
        *,
        hz=60,
        control_hz=20,
        input_units="raw",
        response="instant",
        profile=None,
        gain=None,
        delay_s=None,
        lag_rate_s=25.3,
        **kwargs,
    ):
        reference = look_profile(control_hz, PROFILE)["gain"]
        previous = look_profile(control_hz, LEGACY_PROFILE)["gain"]
        if profile is not None:
            if gain is not None:
                raise ValueError("Specify either profile or gain, not both")
            gain = look_profile(control_hz, profile)["gain"]
        if gain is None:
            gain = reference
        if isinstance(gain, bool) or gain not in (1.0, previous, reference):
            raise ValueError("Expected the v2, v1 or legacy 1x gain")
        self.rate_profile = (
            PROFILE
            if gain == reference
            else LEGACY_PROFILE
            if gain == previous
            else "legacy"
        )
        self.version = MODEL_VERSION if gain == reference else LEGACY_MODEL_VERSION
        if input_units not in ("raw", "scaled") or response not in (
            "instant",
            "lagged",
        ):
            raise ValueError("Expected raw/scaled and instant/lagged")
        if delay_s is None:
            delay_s = 1 / 60 if gain == 1 else 0.025
        if (
            not isfinite(delay_s)
            or not 0 <= delay_s <= 0.25
            or not isfinite(lag_rate_s)
            or lag_rate_s <= 0
        ):
            raise ValueError("Invalid camera latency")
        self.profile = CameraProfile(
            control_hz,
            float(gain),
            input_units,
            response,
            float(delay_s),
            float(lag_rate_s),
        )
        super().__init__(character, hz=hz, **kwargs)

    @classmethod
    def from_header(cls, header, **kwargs):
        """No look_response field means legacy 1x even for a 20 Hz log."""
        if {"gain", "control_hz", "profile"}.intersection(kwargs):
            raise ValueError(
                "Control frequency and rate profile must come from the header"
            )
        return cls(
            control_hz=header.get("hz", 20), gain=recording_gain(header), **kwargs
        )

    @property
    def gain(self):
        return self.profile.gain

    @property
    def control_hz(self):
        return self.profile.control_hz

    def _clear(self):
        super()._clear()
        self._pending = []
        self._yaw_lag = 0.0
        self._pitch_lag = 0.0

    @property
    def state(self):
        s = super().state
        s.control_yaw = s.camera_yaw
        s.control_pitch = s.camera_pitch
        if self.profile.response == "lagged":
            s.camera_yaw = _wrap(s.control_yaw - self._yaw_lag)
            s.camera_pitch = s.control_pitch - self._pitch_lag
        return s

    def snapshot(self):
        return LookSnapshot(
            super().snapshot(),
            self.profile,
            tuple(self._pending),
            self._yaw_lag,
            self._pitch_lag,
        )

    def restore(self, snapshot):
        if not isinstance(snapshot, LookSnapshot) or snapshot.profile != self.profile:
            raise ValueError("Incompatible look response or units")
        super().restore(snapshot.core)
        self._pending = list(snapshot.pending)
        self._yaw_lag = snapshot.yaw_lag
        self._pitch_lag = snapshot.pitch_lag
        return self.state

    def drive(self, gait, look_yaw=0.0, look_pitch=0.0, dt=None, *, record=False):
        """Issue one stop / W walk / W run / W sprint decision."""
        if gait not in ("stop", "walk", "run", "sprint"):
            raise ValueError("Expected stop, walk, run or sprint")
        return self._decision(
            dict(
                forward=int(gait != "stop"),
                gait="keep" if gait == "stop" else "walk" if gait == "walk" else "run",
                sprint=gait == "sprint",
                look_yaw=detent(look_yaw),
                look_pitch=detent(look_pitch),
            ),
            dt,
            record,
            scaled=False,
        )

    def advance(self, command, dt=None, *, record=False):
        """Apply exactly one command. A longer interval does not repeat it."""
        return self._decision(
            command, dt, record, scaled=self.profile.input_units == "scaled"
        )

    def _decision(self, command, dt, record, scaled):
        if dt is None:
            dt = 1 / self.control_hz
        if not isfinite(dt) or not 1e-6 <= dt <= 0.25:
            raise ValueError("Expected the actual interval in seconds up to 250 ms")
        tick = round(dt * self.hz) / self.hz
        if tick and abs(dt - tick) < 1.01e-6:
            dt = tick
        if command.get("jump_id") is not None:
            raise ValueError("Jump is outside the planar model")
        mode = command.get("gait", "keep")
        if mode not in ("keep", "walk", "run"):
            raise ValueError("Use drive for the four-gait interface")
        from ..motion import GAITS

        gait = (
            "Sprint"
            if command.get("sprint")
            else GAITS[min(self.schedule.gait, 1)]
            if mode == "keep"
            else mode.title()
        )
        f = _number(command.get("forward", 0), 1, "forward")
        r = _number(command.get("right", 0), 1, "right")
        cap = self.gain if scaled else 1.0
        gain = 1.0 if scaled else self.gain
        yaw = _number(command.get("look_yaw", 0), cap, "look_yaw") * gain * YAW_DEGREES
        pitch = (
            _number(command.get("look_pitch", 0), cap, "look_pitch")
            * gain
            * PITCH_DEGREES
        )
        activity = 2.0 if yaw or pitch else 0.0
        if self.profile.response == "lagged" and activity:
            self._pending.append((self.profile.delay_s, yaw, pitch))
            yaw = pitch = 0.0
        return self.step(
            f,
            r,
            gait=gait,
            camera_dx=yaw,
            camera_dy=pitch,
            look_activity=activity,
            duration=dt,
            record=record,
        )

    def _advance(self, action, dt, count, record):
        if self.profile.response == "instant":
            return super()._advance(action, dt, count, record)
        rows = []
        factor = exp(-self.profile.lag_rate_s * dt)
        for _ in range(count):
            cmd = Action.from_buffer_copy(action)
            self._yaw_lag *= factor
            self._pitch_lag *= factor
            rest = []
            for delay, yaw, pitch in self._pending:
                if delay > dt + 1e-10:
                    rest.append((delay - dt, yaw, pitch))
                    continue
                # Integrate each delivered pulse over its remaining tick time.
                # Clamp the target before filtering to avoid hidden pitch debt.
                a = self._state.camera_pitch + cmd.pitch_delta
                b = min(
                    self.settings.pitch_max, max(self.settings.pitch_min, a + pitch)
                )
                weight = exp(-self.profile.lag_rate_s * max(0.0, dt - delay))
                self._yaw_lag += yaw * weight
                self._pitch_lag += (b - a) * weight
                cmd.yaw_delta += yaw
                cmd.pitch_delta += b - a
                cmd.look_activity = 2.0
            self._pending = rest
            states = super()._advance(cmd, dt, 1, record)
            if record:
                rows.extend(states)
        return rows
