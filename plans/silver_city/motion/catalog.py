"""Bind local PC motion data to the portable kernel. No game or network access."""

import hashlib
import json
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ._native import GAITS, ROOT, Config, Curve, Key

DEFAULT_DATA = ROOT / "plans/silver_city/data/extracted/pc-1.0.0.28/motion/parsed"


@dataclass(frozen=True)
class Settings:
    """Calibration values. Capsule dimensions are metadata only on the flat plane."""

    friction_factor: float = 2.0
    brake_substep: float = 1 / 33
    deadzone: float = 0.0
    pitch_min: float = -60
    pitch_max: float = 50
    assist: bool = True
    yaw_per_count: float = 0.1
    pitch_per_count: float = -0.1
    radius: float = 42.0
    half_height: float = 96.0

    def __post_init__(self):
        if not all(math.isfinite(v) for v in vars(self).values()):
            raise ValueError("设置必须是有限数值")
        if not (0 <= self.deadzone < 1 and self.friction_factor >= 0 and self.brake_substep > 0):
            raise ValueError("死区、摩擦倍率或制动子步长无效")
        if not (-90 <= self.pitch_min < self.pitch_max <= 90):
            raise ValueError("俯仰范围无效")
        if not 0 < self.radius <= self.half_height:
            raise ValueError("胶囊体半高应大于或等于半径")


DEFAULT_SETTINGS = Settings()


def _curve(raw):
    keys = raw["keys"]
    if not 1 <= len(keys) <= 8:
        raise ValueError(f"曲线关键点数量不受支持 {len(keys)}")
    result = Curve(count=len(keys))
    last = -math.inf
    for i, k in enumerate(keys):
        if k["interp_mode"] not in (0, 1, 2) or k["tangent_weight_mode"] != 0:
            raise ValueError("当前只支持无权重线性、常量和三次曲线")
        values = k["time"], k["value"], k["arrive_tangent"], k["leave_tangent"], k["interp_mode"]
        if not all(map(math.isfinite, values)) or values[0] <= last:
            raise ValueError("曲线关键点必须有限且严格递增")
        result.keys[i] = Key(*values)
        last = values[0]
    return result


def _axis(out, params, axis, curves):
    q = params[axis + "ParameterCollection"]
    use_pitch = axis == "Pitch" or q["UsePitchResetActivationParameters"]
    gate = "Pitch" if use_pitch else "Yaw"
    a = params[gate + "ParameterCollection"]
    out.enabled = params[axis + "ResetEnabled"]
    out.start_active = a["Active" + gate + "ResetOnInitialise"]
    out.threshold = a[gate + "ResetStickThreshold"]
    out.delay = a[gate + "ResetStickInactiveTimeThreshold"]
    out.target_rate = q["Target" + axis + "InterpolationSpeed"]
    out.up_rate = q[axis + "ResetSpeedIncreaseInterpolationSpeed"]
    out.down_rate = q[axis + "ResetSpeedDecreaseInterpolationSpeed"]
    out.change_rate = q[axis + "ChangeInterpolationSpeed"]
    out.completion = q[axis + "ChangeInterpolationCompletionThreshold"]
    out.error_epsilon = q["Compute" + axis + "Difference_Threshold"]
    out.output_epsilon = q["ComputeCurrent" + axis + "Change_Threshold"]
    if axis == "Pitch" and q["PitchResetMode"].split("::")[-1] != "Slope":
        raise ValueError("平地俯仰仅支持 Slope")
    target = (
        "TargetYaw_RelativeYawMappingCurve" if axis == "Yaw" else "TargetPitch_SlopeMappingCurve"
    )
    weight = (
        "YawDifference_FollowSpeedMultiplier"
        if axis == "Yaw"
        else "PitchDifference_FollowSpeedMultiplierCurve"
    )
    out.target = curves[q[target]]
    out.speed = curves[q[axis + "ResetSpeed_PlayerSpeedMappingCurve"]]
    out.multiplier = curves[q[weight]]


class Catalog:
    """Load once, validate references, and copy immutable templates on reset."""

    def __init__(self, data_dir=None):
        self.source = Path(data_dir or os.environ.get("FLAT_MOTION_DATA", DEFAULT_DATA)).resolve()

        def read(name):
            raw = (self.source / (name + ".json")).read_bytes()
            return json.loads(raw.decode("utf-8-sig"))

        profiles, cameras, curves = map(read, ("characters", "camera-assist", "curves"))
        capsules = read("capsules") if (self.source / "capsules.json").is_file() else {}
        curve_cache = _CurveLookup(curves)
        self._templates = {}
        self._capsules = {}
        self.names = {}
        self._lookup = {}
        for row in profiles:
            if not row["camera_assist"]:
                continue
            pid, name = row["id"], row["internal_name"]
            if pid in self.names or name.casefold() in self._lookup:
                raise ValueError(f"角色编号或名称重复 {pid}, {name}")
            cfg = Config()
            if str(pid) in capsules:
                radius, height = (float(capsules[str(pid)][k]) for k in ("radius", "half_height"))
                if not 0 < radius <= height or not math.isfinite(height):
                    raise ValueError(f"{name} 的胶囊体尺寸无效")
                self._capsules[pid] = (radius, height)
            for i, gait in enumerate(GAITS):
                src = row["move"]["NormalMoveParamMap"][gait]
                dst = cfg.modes[i]
                dst.speed = src["MaxSpeed"]
                dst.acceleration = src["MaxAcceleration"]
                dst.deceleration = src["BrakingDeceleration"]
                dst.friction = src["Friction"]
                dst.yaw_rate = src["RotationYawRate"]
                dst.static_rate = src["bStaticRotRate"]
                if src["RotYawRateCurve"]:
                    dst.rotation = curve_cache[src["RotYawRateCurve"]]
                if (
                    not all(
                        math.isfinite(v) and v >= 0
                        for v in (
                            dst.speed,
                            dst.acceleration,
                            dst.deceleration,
                            dst.friction,
                            dst.yaw_rate,
                        )
                    )
                    or dst.speed == 0
                ):
                    raise ValueError(f"{name} 的 {gait} 参数无效")
            modes = {
                m.split("::")[-1]: r["ParametersCollection"]
                for ref in row["camera_assist"]
                for r in cameras[ref]
                for m in r["CameraViewStateEnum"]
            }
            for i, mode in enumerate(("Locomotion", "Sprint")):
                for axis in ("Yaw", "Pitch"):
                    _axis(getattr(cfg.cameras[i], axis.lower()), modes[mode], axis, curve_cache)
            self.names[pid] = name
            self._lookup[name.casefold()] = pid
            self._lookup[str(pid)] = pid
            self._templates[pid] = bytes(cfg)
        if not self.names:
            raise ValueError("找不到带有移动与镜头参数的角色")
        # An exported portable profile and the full PC data must be snapshot-compatible.
        sha = hashlib.sha256(b"FlatMotion/1")
        for pid in sorted(self.names):
            sha.update(json.dumps([pid, self.names[pid], self._capsules.get(pid)]).encode())
            sha.update(self._templates[pid])
        self.fingerprint = sha.hexdigest()

    def resolve(self, character):
        try:
            return self._lookup[str(character).casefold()]
        except KeyError:
            raise ValueError(
                f"没有角色 {character}，可选 {', '.join(self.names.values())}"
            ) from None

    def config(self, character, settings=DEFAULT_SETTINGS):
        cfg = Config.from_buffer_copy(self._templates[self.resolve(character)])
        for field in (
            "friction_factor",
            "brake_substep",
            "deadzone",
            "pitch_min",
            "pitch_max",
            "assist",
        ):
            setattr(cfg, field, getattr(settings, field))
        return cfg

    def capsule(self, character, settings=DEFAULT_SETTINGS):
        """Return radius, half-height and whether the profile has an explicit override."""
        pid = self.resolve(character)
        size = self._capsules.get(pid, (settings.radius, settings.half_height))
        return *size, pid in self._capsules


class _CurveLookup:
    def __init__(self, curves):
        self.curves = curves
        self._cache = {}

    def __getitem__(self, ref):
        if ref not in self._cache:
            self._cache[ref] = _curve(self.curves[ref])
        return self._cache[ref]


@lru_cache(maxsize=4)
def get_catalog(data_dir=None):
    return Catalog(data_dir)
