"""Small, local action-conditioned predictors. No game calls or training dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, hypot, isfinite, radians, sin
from pathlib import Path

import numpy as np

from .motion_state import ground_speed_profile

WEIGHTS = Path(__file__).resolve().parents[2] / "data" / "motion" / "ground_v2.npz"
FORMAT = "silver_ground_response.v2"
SCALE = 450.0
GAIT_LIMITS = {"walk": 150.0, "run": 450.0, "sprint": 701.003}


def local(yaw, x, y):
    a = radians(yaw)
    return x * cos(a) + y * sin(a), y * cos(a) - x * sin(a)


def aligned(axis, x, y):
    f, r = axis
    return x * f + y * r, y * f - x * r


def unit(x, y):
    n = hypot(x, y)
    return (x / n, y / n) if n > 1e-6 else (1.0, 0.0)


def gait_of(state):
    s = state.get("support")
    if not s or s.get("grounded") is not True or s.get("mode") != "walking":
        return None
    if s.get("gait"):
        return s["gait"] if s["gait"] in GAIT_LIMITS else None
    # Reprocess older recordings from the same calibrated game build.
    if (
        (state.get("control") or {}).get("local_pawn")
        and (state.get("sample") or {}).get("center_source") == "player"
        and (state.get("world") or {}).get("map_id") == "SP_OW_Main"
    ):
        return ground_speed_profile(s.get("max_walk_speed_cm_s"), s.get("max_speed_cm_s"))
    return None


@dataclass(frozen=True)
class Snapshot:
    ms: float
    yaw: float
    vx: float
    vy: float
    prev_vx: float
    prev_vy: float
    heading: tuple
    forward: float
    right: float
    shift: bool
    gait: str
    held_ms: float
    gait_ms: float
    avg_speed: float
    speed_span: float
    at_limit: float
    sustained_ms: float
    gait_distance: float

    @property
    def speed(self):
        return hypot(self.vx, self.vy)


class History:
    """Features are causal and shared by training and deployment."""

    def __init__(self):
        self.last = None
        self.speeds = []

    def observe(self, state):
        s, p, v = state.get("sample"), state.get("pose"), state.get("velocity")
        gait = gait_of(state)
        if not gait or not s or not p or not v or v.get("source") != "game":
            self.last = None
            self.speeds.clear()
            return None
        now, yaw = s["ms"], p["yaw"]
        if not all(
            type(n) in (int, float) and isfinite(n)
            for n in (now, yaw, p["character_yaw"], *p["feet_xyz_cm"], *v["xyz_cm_s"])
        ):
            self.last = None
            self.speeds.clear()
            return None
        cmd = state["command"] or {}
        f, r = cmd.get("forward", 0.0), cmd.get("right", 0.0)
        shift = cmd.get("sprint_requested", False)
        return self.advance(now, yaw, p["character_yaw"], v["xyz_cm_s"][:2], gait, f, r, shift, reset=s.get("reset"))

    def advance(self, now, yaw, character_yaw, velocity_xy, gait, f, r, shift, *, reset=False):
        """Shared kinematics for validated telemetry and explicitly simulated states."""
        prev = self.last
        if prev and (reset or not 0 < now - prev.ms <= 150):
            prev = None
        vx, vy = local(yaw, *velocity_xy)
        pvx, pvy = local(yaw - prev.yaw, prev.vx, prev.vy) if prev else (vx, vy)
        age = gait_age = sustained = gait_distance = 0.0
        if not prev:
            self.speeds.clear()
        if prev:
            if prev.gait == gait:
                gait_age = now - prev.ms + prev.gait_ms
                gait_distance = prev.gait_distance + 0.0005 * (now - prev.ms) * (prev.speed + hypot(vx, vy))
            if (prev.forward, prev.right, prev.shift) == (f, r, shift):
                age = now - prev.ms + prev.held_ms
            if f * prev.forward + r * prev.right > 0.85:
                sustained = now - prev.ms + prev.sustained_ms
        self.speeds.append((now, hypot(vx, vy)))
        self.speeds = [(t, speed) for t, speed in self.speeds if now - t <= 275]
        speeds = [speed for _, speed in self.speeds]
        cap = GAIT_LIMITS[gait]
        fraction = sum(abs(x - cap) < 3.0 for x in speeds) / len(speeds)
        angle = radians(character_yaw - yaw)
        self.last = Snapshot(
            now,
            yaw,
            vx,
            vy,
            pvx,
            pvy,
            (cos(angle), sin(angle)),
            f,
            r,
            shift,
            gait,
            age,
            gait_age,
            sum(speeds) / len(speeds),
            max(speeds) - min(speeds),
            fraction,
            sustained,
            gait_distance,
        )
        return self.last


def stop_features(st):
    """Use the velocity frame, predicting longitudinal coasting and lateral drift."""
    basis = unit(st.vx, st.vy) if st.speed > 15 else unit(st.forward, st.right)
    ps, pt = aligned(basis, st.prev_vx, st.prev_vy)
    hx, hy = aligned(basis, *st.heading)
    ax, ay = aligned(basis, st.forward, st.right)
    return basis, [
        st.speed / SCALE,
        ps / SCALE,
        pt / SCALE,
        ax,
        ay,
        hx,
        hy,
        st.gait == "walk",
        st.gait == "sprint",
        st.shift,
        min(1.0, st.held_ms / 600.0),
        min(1.0, st.gait_ms / 350.0),
        bool(st.forward or st.right),
        basis[0],
        basis[1],
        st.avg_speed / SCALE,
        st.speed_span / SCALE,
        st.at_limit,
        min(1.0, st.sustained_ms / 1500.0),
        min(1.0, st.gait_distance / 280.0),
        abs(basis[1]),
    ]


def action_features(st, command, horizon):
    """Rotate into the proposed command frame. Reflection augments left and right."""
    r, f = command.axes
    basis = unit(f, r)
    if not (f or r):
        basis = unit(st.vx, st.vy)
    vx, vy = aligned(basis, st.vx, st.vy)
    ps, pt = aligned(basis, st.prev_vx, st.prev_vy)
    hx, hy = aligned(basis, *st.heading)
    ax, ay = aligned(basis, st.forward, st.right)
    walk = command.gait == "walk" or (command.gait == "keep" and st.gait == "walk" and not command.sprint)
    return basis, [
        vx / SCALE,
        vy / SCALE,
        ps / SCALE,
        pt / SCALE,
        hx,
        hy,
        ax,
        ay,
        st.gait == "walk",
        st.gait == "sprint",
        st.shift,
        min(1.0, st.held_ms / 600.0),
        min(1.0, st.gait_ms / 350.0),
        hypot(f, r),
        walk,
        command.sprint,
        basis[0],
        basis[1],
        horizon / 0.25,
        st.avg_speed / SCALE,
        st.speed_span / SCALE,
        st.at_limit,
        min(1.0, st.sustained_ms / 900.0),
    ]


# Indices whose signs change under a left/right reflection.
MIRROR = {"stop": (2, 4, 6, 14), "motion": (1, 3, 5, 7, 17)}
DIMS = {"stop": (21, 2), "motion": (23, 4)}


def reflect(x, kind):
    mirrored = x.copy()
    mirrored[:, MIRROR[kind]] *= -1
    return mirrored


def _unrotate(values, bases):
    out = np.empty_like(values)
    f, r = bases[:, 0:1], bases[:, 1:2]
    out[:, ::2] = f * values[:, ::2] - r * values[:, 1::2]
    out[:, 1::2] = r * values[:, ::2] + f * values[:, 1::2]
    return out


class GroundResponse:
    """Vectorized NumPy inference. Weights contain only finite float arrays."""

    def __init__(self, path=WEIGHTS):
        self.layers = {}
        with np.load(path, allow_pickle=False) as data:
            if str(data["format"]) != FORMAT:
                raise ValueError("Incompatible movement model")
            self.name = str(data["name"])
            for kind, (inputs, outputs) in DIMS.items():
                members = []
                count = int(data[kind + "_count"])
                if not 1 <= count <= 8:
                    raise ValueError("Invalid ensemble size")
                for i in range(count):
                    prefix = f"{kind}_{i}_"
                    shapes = [(inputs, 48), (48,), (48, 32), (32,), (32, outputs), (outputs,)]
                    net = [data[prefix + str(k)] for k in range(len(shapes))]
                    if not all(
                        x.shape == size and x.dtype == np.float32 and np.isfinite(x).all()
                        for x, size in zip(net, shapes)
                    ):
                        raise ValueError("Corrupt motion network")
                    members.append(net)
                self.layers[kind] = members

    def batch(self, name, items):
        basis, features = zip(*items)
        x = np.asarray(features, dtype=np.float32)
        if not np.isfinite(x).all():
            raise ValueError("Nonfinite motion features")
        n = len(x)
        x = np.concatenate([x, reflect(x, name)])
        values = []
        for w1, b1, w2, b2, w3, b3 in self.layers[name]:
            y = np.tanh(x @ w1 + b1)
            y = np.tanh(y @ w2 + b2) @ w3 + b3
            y[n:, 1::2] *= -1
            values.append((y[:n] + y[n:]) * 0.5)
        pred = np.stack(values)
        basis = np.asarray(basis, dtype=np.float32)
        return _unrotate(pred.mean(axis=0), basis), np.linalg.norm(pred.std(axis=0)[:, :2], axis=1)

    def stopping(self, st):
        if st.speed < 3.0 and not (st.forward or st.right):
            return 0.0, 0.0, 0.0
        y, uncertainty = self.batch("stop", [stop_features(st)])
        return float(y[0, 0] * 150.0), float(y[0, 1] * 150.0), float(uncertainty[0] * 150.0)

    def rollout(self, st, commands, horizon=0.20):
        """Predict end position delta and velocity relative to the fixed starting camera."""
        if not 0.1 <= horizon <= 0.30 or not commands:
            raise ValueError("Use a 100–300 ms nonempty forecast")
        y, uncertainty = self.batch("motion", [action_features(st, cmd, horizon) for cmd in commands])
        y[:, :2] *= SCALE * horizon
        y[:, 2:] *= SCALE
        return y, uncertainty * SCALE * horizon
