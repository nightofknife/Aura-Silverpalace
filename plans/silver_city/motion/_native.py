"""Plain data bindings for the allocation-free motion kernel."""

import ctypes as ct
import os
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
NATIVE = ROOT / "native" / "flat_motion"
BUILD = NATIVE / "build"
LIBRARY = "flat_motion" + (
    ".dll" if os.name == "nt" else ".dylib" if sys.platform == "darwin" else ".so"
)
GAITS = ("Walk", "Run", "Sprint")


def _numbers(names):
    return [(name, ct.c_double) for name in names.split()]


class Key(ct.Structure):
    _fields_ = _numbers("x y arrive leave interp")


class Curve(ct.Structure):
    _fields_ = [("count", ct.c_double), ("keys", Key * 8)]


class Gait(ct.Structure):
    _fields_ = _numbers("speed acceleration deceleration friction yaw_rate static_rate") + [
        ("rotation", Curve)
    ]


class Axis(ct.Structure):
    _fields_ = _numbers(
        "enabled start_active threshold delay target_rate up_rate down_rate "
        "change_rate completion error_epsilon output_epsilon"
    ) + [("target", Curve), ("speed", Curve), ("multiplier", Curve)]


class Camera(ct.Structure):
    _fields_ = [("yaw", Axis), ("pitch", Axis)]


class Config(ct.Structure):
    _fields_ = _numbers("friction_factor brake_substep deadzone pitch_min pitch_max assist") + [
        ("modes", Gait * 3),
        ("cameras", Camera * 2),
    ]


class Action(ct.Structure):
    _fields_ = _numbers("forward right yaw_delta pitch_delta look_activity gait")


class State(ct.Structure):
    _fields_ = _numbers(
        "time frame x y z vx vy ax ay speed distance "
        "character_yaw camera_yaw camera_pitch input_yaw input_gain gait "
        "turn_rate brake camera_mode look_strength "
        "yaw_idle yaw_timer yaw_active yaw_speed yaw_step yaw_blending yaw_target "
        "pitch_idle pitch_timer pitch_active pitch_speed pitch_step pitch_blending pitch_target"
    )

    @property
    def position(self):
        return self.x, self.y, self.z

    @property
    def velocity(self):
        return self.vx, self.vy, 0.0

    @property
    def acceleration(self):
        return self.ax, self.ay, 0.0

    @property
    def moving(self):
        return self.speed > 1e-6

    @property
    def movement_state(self):
        return GAITS[int(self.gait)] if self.moving else "Idle"

    def as_dict(self):
        return {key: getattr(self, key) for key, _ in self._fields_}


@lru_cache(maxsize=1)
def library():
    path = Path(os.environ.get("FLAT_MOTION_LIBRARY", BUILD / LIBRARY)).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"{path} 缺失，请执行 python -m plans.silver_city.motion.build")
    dll = ct.CDLL(str(path))
    dll.sm_version.argtypes = []
    dll.sm_size.argtypes = [ct.c_int]
    if dll.sm_version() != 1 or any(
        dll.sm_size(i) != ct.sizeof(t) for i, t in enumerate((Config, State, Action))
    ):
        raise RuntimeError("动态库与 Python 接口版本不符，请重新构建。")
    common = [ct.POINTER(Config), ct.POINTER(State), ct.POINTER(Action), ct.c_double, ct.c_int]
    dll.sm_advance.argtypes = common + [ct.POINTER(State)]
    dll.sm_batch.argtypes = common + [ct.c_int]
    dll.sm_curve.argtypes = [ct.POINTER(Curve), ct.c_double]
    dll.sm_curve.restype = ct.c_double
    return dll
