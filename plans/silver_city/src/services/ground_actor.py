"""Small PC action policy. Training and inference share the same camera-relative observation."""

from __future__ import annotations

from hashlib import sha256
from math import hypot
from pathlib import Path

import numpy as np

from .drive_command import Drive
from .drive_look import quantize_look
from .ground_response import local

FORMAT = "silver_ground_actor.v1"
WEIGHTS = Path(__file__).resolve().parents[2] / "data" / "motion" / "actor_v1.npz"
# The first logit is neutral. The other eight directions run clockwise from W.
KEYS = ((0, 0), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
GAITS = ("walk", "run", "sprint")
FEATURES = (
    "target_f",
    "target_r",
    "distance",
    "radius",
    "next_f",
    "next_r",
    "next_distance",
    "clear_length",
    "body_f",
    "body_r",
    "velocity_f",
    "velocity_r",
    "prev_vf",
    "prev_vr",
    "held_f",
    "held_r",
    "shift",
    "walk",
    "run",
    "sprint",
    "held_time",
    "gait_time",
    "can_turn",
    "allow_sprint",
    "turn_cos",
    "turn_sin",
)
# Direction logits, gait logits, yaw for each non-neutral direction.
SIZES = (len(FEATURES), 64, 64, len(KEYS) + len(GAITS) + 8)


def encode(obs):
    """One causal observation. No absolute location, route identity, or future game state."""
    s = obs.motion
    x, y, _ = obs.feet_cm
    gx, gy, _ = obs.target_cm
    f, r = local(s.yaw, gx - x, gy - y)
    d = hypot(f, r)
    nf = nr = length = 0.0
    if obs.next_cm is not None:
        nf, nr = local(s.yaw, obs.next_cm[0] - gx, obs.next_cm[1] - gy)
        length = hypot(nf, nr)
        nf, nr = nf / max(length, 1e-6), nr / max(length, 1e-6)
    row = (
        f / max(d, 1e-6),
        r / max(d, 1e-6),
        min(d / 1000, 2),
        min(obs.radius_cm / 100, 2),
        nf,
        nr,
        min(length / 1000, 2),
        min(obs.straight_cm / 1000, 2),
        *s.heading,
        s.vx / 700,
        s.vy / 700,
        s.prev_vx / 700,
        s.prev_vy / 700,
        s.forward,
        s.right,
        float(s.shift),
        float(s.gait == "walk"),
        float(s.gait == "run"),
        float(s.gait == "sprint"),
        min(s.held_ms / 1000, 1),
        min(s.gait_ms / 1000, 2),
        float(obs.can_turn),
        float(obs.allow_sprint),
        *obs.turn,
    )
    return np.asarray(row, dtype=np.float32)


def decode(output, *, can_turn, allow_sprint):
    """Decode PC actions. The executor handles held keys and confirms walk-mode changes."""
    scores = np.asarray(output)
    if scores.shape != (SIZES[-1],) or not np.isfinite(scores).all():
        raise ValueError("Invalid action policy output")
    key = int(np.argmax(scores[:9]))
    forward, right = KEYS[key]
    gait = GAITS[int(np.argmax(scores[9 : 12 if key and allow_sprint else 11]))]
    yaw = float(scores[11 + key]) if can_turn and key else 0.0
    return Drive(
        forward=forward,
        right=right,
        gait="run" if gait == "sprint" else gait,
        sprint=gait == "sprint",
        look_yaw=quantize_look(yaw) if abs(yaw) > 0.065 else 0.0,
    )


class GroundActor:
    """Direct-action network for passage. With no further target this policy ends the request."""

    def __init__(self, path=WEIGHTS):
        path = Path(path)
        self.name = sha256(path.read_bytes()).hexdigest()[:12]
        with np.load(path, allow_pickle=False) as a:
            if str(a["format"]) != FORMAT or tuple(a["features"]) != FEATURES:
                raise ValueError("Incompatible ground policy")
            self.layers = []
            for i, (n, m) in enumerate(zip(SIZES, SIZES[1:])):
                w, b = a[f"w{i}"], a[f"b{i}"]
                if any(
                    x.dtype != np.float32 or x.shape != dims or not np.isfinite(x).all()
                    for x, dims in ((w, (n, m)), (b, (m,)))
                ):
                    raise ValueError("Invalid ground policy layer")
                self.layers.append((w, b))

    def predict(self, features):
        x = np.asarray(features, dtype=np.float32)
        if x.ndim not in (1, 2) or x.shape[-1] != SIZES[0] or not np.isfinite(x).all():
            raise ValueError("Invalid ground policy input")
        for w, b in self.layers[:-1]:
            x = np.maximum(x @ w + b, 0.0)
        w, b = self.layers[-1]
        return x @ w + b

    def __call__(self, obs):
        if obs.arrived:
            return None
        return decode(self.predict(encode(obs)), can_turn=obs.can_turn, allow_sprint=obs.allow_sprint)
