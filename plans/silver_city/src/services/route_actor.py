"""PC route policy. Each invocation consumes only a camera-local XYZ polyline."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import numpy as np

from .drive_look import PROFILE, archive_profile
from .forward_actor import decode
from .route_window import WINDOWS_CM

WEIGHTS = Path(__file__).resolve().parents[2] / "data" / "motion" / "route_xyz_v2.npz"
LEGACY_FORMAT = "silver_route_xyz.v1"
FORMAT = "silver_route_xyz.v2"
SHAPES = {
    "embed.weight": (64, 30),
    "embed.bias": (64,),
    "project.weight": (64, 64),
    "project.bias": (64,),
    "gru.weight_ih_l0": (192, 64),
    "gru.bias_ih_l0": (192,),
    "gru.weight_hh_l0": (192, 64),
    "gru.bias_hh_l0": (192,),
    "readout.weight": (64, 128),
    "readout.bias": (64,),
    "out.weight": (6, 64),
    "out.bias": (6,),
}


def sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -70.0, 70.0)))


def silu(x):
    return x * sigmoid(x)


class RouteActor:
    """One independent recurrent state per route session. No PyTorch at runtime."""

    def __init__(self, path=WEIGHTS):
        path = Path(path)
        self.name = "xyz-" + sha256(path.read_bytes()).hexdigest()[:12]
        with np.load(path, allow_pickle=False) as f:
            self.look_profile = archive_profile(f)
            self.horizon_m = int(f["horizon"])
            if (
                str(f["format"]) != (FORMAT if self.look_profile == PROFILE else LEGACY_FORMAT)
                or self.horizon_m not in WINDOWS_CM
                or tuple(f["distances_cm"]) != WINDOWS_CM[self.horizon_m]
            ):
                raise ValueError("Incompatible XYZ steering network")
            self.params = {}
            for k, shape in SHAPES.items():
                value = f[k]
                if value.dtype != np.float32 or value.shape != shape or not np.isfinite(value).all():
                    raise ValueError(f"Incompatible route network parameter {k}")
                self.params[k] = np.ascontiguousarray(value)
        self.scale = np.array(WINDOWS_CM[self.horizon_m], dtype=np.float32)[:, None]
        self.center = np.array([0.98, 0.0, 0.19], dtype=np.float32)
        self.reset()

    def reset(self):
        self.memory = np.zeros(64, dtype=np.float32)

    def step(self, xyz):
        points = np.asarray(xyz, dtype=np.float32)
        if points.shape != (10, 3) or not np.isfinite(points).all():
            raise ValueError("Expected ten finite camera-local XYZ points")
        p = self.params
        x = (points / self.scale - self.center).reshape(30)
        a = silu(p["embed.weight"] @ x + p["embed.bias"])
        a = silu(p["project.weight"] @ a + p["project.bias"])
        # PyTorch GRU gate order is reset, update, candidate.
        gi = p["gru.weight_ih_l0"] @ a + p["gru.bias_ih_l0"]
        gh = p["gru.weight_hh_l0"] @ self.memory + p["gru.bias_hh_l0"]
        gates = sigmoid(gi[:128] + gh[:128])
        new = np.tanh(gi[128:] + gates[:64] * gh[128:])
        self.memory = new + gates[64:] * (self.memory - new)
        y = silu(p["readout.weight"] @ np.concatenate((a, self.memory)) + p["readout.bias"])
        out = p["out.weight"] @ y + p["out.bias"]
        out[4:] = np.tanh(out[4:])
        return out

    def __call__(self, xyz):
        return decode(self.step(xyz), allow_sprint=True)
