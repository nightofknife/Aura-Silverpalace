"""Causal route observations for a W-only, camera-steered policy."""

from __future__ import annotations

from bisect import bisect_right
from math import atan2, degrees, dist, hypot, isfinite

import numpy as np

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_look import LEGACY_PITCH_DPS, LEGACY_YAW_DPS
from .ground_path import wrap

HORIZONS = (135.0, 235.0, 410.0)
TURN_SPAN_CM = 190.0
SPRINT_TURN_DPS = 50.0
SPRINT_SPEED_CM_S = 701.0


def sprint_preview(legs):
    """Distance beyond each gate before a bend needs more steering at sprint speed.

    Use two chords at equal distances along the route. Summing angles by
    waypoint count would classify a finely sampled arc as a different road.
    This is a network feature, not a restriction on the emitted action.
    """
    lengths = [0.0]
    for leg in legs:
        lengths.append(lengths[-1] + leg.length)

    def point(s):
        t = max(0.0, min(s, lengths[-1]))
        i = min(len(legs) - 1, bisect_right(lengths, t) - 1)
        a, b = legs[i].start, legs[i].axis
        return a[0] + b[0] * (t - lengths[i]), a[1] + b[1] * (t - lengths[i])

    preview = [(0.0, False)] * len(legs)
    room, run_exit = 0.0, False
    for i in range(len(legs) - 2, -1, -1):
        s = lengths[i + 1]
        p = legs[i].target
        a = point(s - TURN_SPAN_CM)
        b = point(s + TURN_SPAN_CM)
        incoming = atan2(p[1] - a[1], p[0] - a[0])
        outgoing = atan2(b[1] - p[1], b[0] - p[0])
        span = abs(wrap(degrees(outgoing - incoming)))
        step = abs(wrap(legs[i + 1].heading - legs[i].heading))
        if span * SPRINT_SPEED_CM_S > SPRINT_TURN_DPS * TURN_SPAN_CM or step > 32.0:
            room = 0.0
            run_exit = max(span, step) <= 50.0
        else:
            room += legs[i + 1].length
        preview[i] = room, run_exit
    return preview


def clip(x, maximum=1.0):
    return max(-maximum, min(maximum, x))


def angles(origin, point, yaw, pitch):
    dx, dy, dz = (b - a for a, b in zip(origin, point))
    h = hypot(dx, dy)
    return (wrap(degrees(atan2(dy, dx)) - yaw) if h > 1 else 0.0), degrees(atan2(dz, h)) - pitch


def aim_error(path, camera, yaw, pitch):
    if path.aim_xyz_cm is not None:
        if (
            not isinstance(camera, (tuple, list))
            or len(camera) != 3
            or not all(type(v) in (int, float) and isfinite(v) for v in camera)
        ):
            raise TargetRuntimeError("follow_aim_unavailable", "No measured camera origin for interaction.")
        return angles(camera, path.aim_xyz_cm, yaw, pitch)
    return (
        wrap(path.end_yaw - yaw) if path.end_yaw is not None else 0.0,
        path.end_pitch - pitch if path.end_pitch is not None else 0.0,
    )


class ForwardWindow:
    def __init__(self):
        self.previous = None
        self.legs = None
        self.aim_error = None
        self.remaining = None

    def _prepare(self, legs):
        self.legs = legs
        self.preview = sprint_preview(legs)
        self.tail = [0.0] * len(legs)
        for i in range(len(legs) - 2, -1, -1):
            self.tail[i] = self.tail[i + 1] + legs[i + 1].length

    def encode(self, obs, legs, *, pitch, camera=None, path=None, aim_only=False):
        if self.legs is not legs:
            self._prepare(legs)
        st = obs.motion
        if not isfinite(pitch):
            raise ValueError("Need current pitch")
        yaw = st.yaw
        yaw_rate = pitch_rate = 0.0
        if self.previous:
            t, y, p = self.previous
            dt = st.ms - t
            if 0 < dt <= 150:
                # Frozen teacher features keep their original physical units.
                # The deployed XYZ student does not take either as an input.
                yaw_rate = clip(1000 * wrap(yaw - y) / (dt * LEGACY_YAW_DPS), 1.6)
                pitch_rate = clip(1000 * (pitch - p) / (dt * LEGACY_PITCH_DPS), 1.6)
        self.previous = st.ms, yaw, pitch
        i = obs.waypoint - 1
        leg = legs[i]
        feet = obs.feet_cm
        left, side, _ = leg.project(feet)
        left = max(0.0, left)
        self.remaining = left + self.tail[i]
        room, run_exit = self.preview[i]
        # On loops the final XY can coincide with the start or a crossing.
        # Only expose the straight-line distance on the final approach.
        last_distance = dist(feet[:2], leg.target[:2]) if i == len(legs) - 1 else self.remaining
        z = leg.height_at(left)
        # Advance only through ordered segments. A self crossing never selects
        # the nearer arm of the other loop.
        head = []
        slope = []
        reference = None
        j = i
        end = left
        for horizon in HORIZONS:
            while end < horizon and j + 1 < len(legs):
                j += 1
                end += legs[j].length
            s = legs[j]
            gap = max(0.0, end - horizon)
            dx = s.target[0] - feet[0] - gap * s.axis[0]
            dy = s.target[1] - feet[1] - gap * s.axis[1]
            dz = s.height_at(gap) - z
            heading = wrap(degrees(atan2(dy, dx)) - yaw) if hypot(dx, dy) > 0.1 else 0.0
            # Sight lines straddling the seam (179 and -179 degrees) must
            # agree on the turn direction when the route starts behind us.
            if reference is None:
                reference = heading
            else:
                heading = reference + wrap(heading - reference)
            head.append(0.0 if aim_only else clip(heading / 45, 2.0))
            slope.append(clip(degrees(atan2(dz, max(70.0, min(horizon, self.remaining)))) / 45))
        turn3 = turn6 = 0.0
        end = left
        for k in range(i + 1, len(legs)):
            if end > 600:
                break
            angle = abs(wrap(legs[k].heading - leg.heading))
            if end <= 310:
                turn3 = max(turn3, angle)
            turn6 = max(turn6, angle)
            end += legs[k].length
        weight = da = dp = 0.0
        self.aim_error = None
        if path is not None and path.has_aim:
            if path.aim_xyz_cm is not None:
                weight = max(0.0, min(1.0, 1.0 - (self.remaining - 125.0) / 550.0))
            if aim_only:
                weight = 1.0
            if weight:
                da, dp = self.aim_error = aim_error(path, camera, yaw, pitch)
        return np.array(
            (
                min(1.0, self.remaining / 500.0),
                min(1.0, obs.straight_cm / 2000.0),
                min(1.0, turn3 / 90),
                min(1.0, turn6 / 90),
                min(1.0, last_distance / 200),
                clip(side / 120.0),
                *head,
                *slope,
                st.speed / 700,
                st.vx / 700,
                st.vy / 700,
                *st.heading,
                float(st.forward > 0),
                float(st.shift),
                float(st.gait == "walk"),
                float(st.gait == "sprint"),
                min(1.0, st.gait_ms / 1000),
                float(obs.allow_sprint),
                pitch / 45,
                yaw_rate,
                pitch_rate,
                weight,
                clip(dp / 45, 2.0),
                clip(da / 45, 2.0),
                float(aim_only),
                min(1.0, (left + room) / 2000.0),
                float(run_exit),
                min(1.0, st.held_ms / 1200.0),
            ),
            dtype=np.float32,
        )
