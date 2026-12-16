"""Forward PC locomotion. The network controls gait and two independent camera rates."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import numpy as np

from .drive_command import Drive
from .drive_look import archive_profile, quantize_look as rate, valid_look

WEIGHTS = Path(__file__).resolve().parents[2] / "data" / "motion" / "forward_v1.npz"
FORMAT = "silver_forward.v2"
GAITS = ("stop", "walk", "run", "sprint")
# Feature order, scales and camera calibration belong to the weight format.
# Angles are relative to the observed camera, never absolute world bearings.
V1_FEATURES = (
    "dist",
    "clear",
    "turn_3",
    "turn_6",
    "remaining",
    "off_path",
    "near",
    "middle",
    "far",
    "slope_near",
    "slope_middle",
    "slope_far",
    "speed",
    "velocity_f",
    "velocity_r",
    "heading_f",
    "heading_r",
    "held",
    "shift",
    "walking",
    "sprinting",
    "gait_time",
    "can_sprint",
    "pitch",
    "yaw_rate",
    "pitch_rate",
    "aim_weight",
    "aim_pitch",
    "aim_yaw",
    "aim_only",
)
FEATURES = V1_FEATURES + ("sprint_room", "run_exit", "input_time")
# Independent heads avoid coupling pitch noise to steering or to gait selection.
V1_HEADS = {
    "gait": (
        (
            "dist",
            "clear",
            "turn_3",
            "turn_6",
            "remaining",
            "off_path",
            "near",
            "middle",
            "speed",
            "held",
            "shift",
            "walking",
            "sprinting",
            "gait_time",
            "can_sprint",
            "aim_only",
        ),
        4,
    ),
    "yaw": (
        (
            "near",
            "middle",
            "far",
            "velocity_f",
            "velocity_r",
            "heading_f",
            "heading_r",
            "held",
            "walking",
            "sprinting",
            "yaw_rate",
            "aim_yaw",
            "aim_only",
        ),
        1,
    ),
    "pitch": (
        ("slope_near", "slope_middle", "slope_far", "pitch", "pitch_rate", "aim_weight", "aim_pitch"),
        1,
    ),
}
HEADS = {**V1_HEADS, "gait": (V1_HEADS["gait"][0] + FEATURES[len(V1_FEATURES) :], 4)}
INDICES = {key: [FEATURES.index(n) for n in names] for key, (names, _) in HEADS.items()}
WIDTH = 48


@dataclass(frozen=True)
class ForwardAction:
    gait: str
    look_yaw: float
    look_pitch: float

    def __post_init__(self):
        if self.gait not in GAITS:
            raise ValueError("Unknown gait")
        if not valid_look(self.look_yaw) or not valid_look(self.look_pitch):
            raise ValueError("Expected a camera rate in steps of 0.01")

    def drive(self) -> Drive:
        return Drive(
            forward=int(self.gait != "stop"),
            gait=self.gait if self.gait in ("walk", "run") else "keep",
            sprint=self.gait == "sprint",
            look_yaw=self.look_yaw,
            look_pitch=self.look_pitch,
        )


def decode(scores, *, allow_sprint):
    if len(scores) != 6 or not np.isfinite(scores).all():
        raise ValueError("Invalid forward policy prediction")
    gait = GAITS[int(np.argmax(scores[: 4 if allow_sprint else 3]))]
    return ForwardAction(gait, rate(scores[4]), rate(scores[5]))


class ForwardActor:
    """A deployment only needs NumPy and a non-pickled parameter archive."""

    def __init__(self, path=WEIGHTS):
        path = Path(path)
        self.name = "forward-" + sha256(path.read_bytes()).hexdigest()[:12]
        self.layers = {}
        with np.load(path, allow_pickle=False) as f:
            self.look_profile = archive_profile(f)
            self.format = str(f["format"])
            legacy = self.format == "silver_forward.v1"
            self.features = V1_FEATURES if legacy else FEATURES
            heads = V1_HEADS if legacy else HEADS
            if self.format not in ("silver_forward.v1", FORMAT) or tuple(f["features"]) != self.features:
                raise ValueError("Incompatible forward network")
            self.indices = {key: [self.features.index(k) for k in names] for key, (names, _) in heads.items()}
            for key, (names, n) in heads.items():
                if tuple(f[key + "_features"]) != names:
                    raise ValueError("Wrong policy head inputs")
                layers = []
                for i, (ni, no) in enumerate(zip((len(names), WIDTH, WIDTH), (WIDTH, WIDTH, n), strict=True)):
                    w, b = f[f"{key}_w{i}"], f[f"{key}_b{i}"]
                    if any(
                        a.dtype != np.float32 or a.shape != sz or not np.isfinite(a).all()
                        for a, sz in ((w, (ni, no)), (b, (no,)))
                    ):
                        raise ValueError("Invalid forward network parameters")
                    layers.append((w, b))
                self.layers[key] = layers

    def predict(self, features):
        a = np.asarray(features, dtype=np.float32)
        if (
            a.ndim not in (1, 2)
            or a.shape[-1] not in (len(self.features), len(FEATURES))
            or not np.isfinite(a).all()
        ):
            raise ValueError("Expected finite forward features")
        outputs = []
        for key, layers in self.layers.items():
            x = a[..., self.indices[key]]
            for w, b in layers[:-1]:
                x = np.maximum(0.0, x @ w + b)
            outputs.append(x @ layers[-1][0] + layers[-1][1])
        return np.concatenate(outputs, axis=-1)

    def __call__(self, features, *, allow_sprint):
        return decode(self.predict(features), allow_sprint=allow_sprint)
