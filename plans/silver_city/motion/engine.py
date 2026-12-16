"""Deterministic planar movement API. Coordinates in cm, angles in degrees."""

from __future__ import annotations

import ctypes as ct
import math
from dataclasses import dataclass

from ._native import GAITS, Action, State, library
from .catalog import DEFAULT_SETTINGS, Catalog, Settings, get_catalog


def _mode(value):
    if value not in GAITS:
        raise ValueError(f"gait 应为 {GAITS}")
    return GAITS.index(value)


def _wrap(angle):
    v = math.fmod(angle, 360)
    return v - 360 if v > 180 else v + 360 if v < -180 else v


def key_axes(keys):
    tokens = {k.strip().upper() for k in keys.split("+")} if keys else set()
    if tokens - set("WASD"):
        raise ValueError(f"无法识别的移动按键 {keys!r}，使用 W、A、S、D 或 W+D 等组合")
    return int("W" in tokens) - int("S" in tokens), int("D" in tokens) - int("A" in tokens)


@dataclass(frozen=True)
class Snapshot:
    """All simulator history needed to continue, excluding recorded output."""

    character_id: int
    data_fingerprint: str
    settings: Settings
    hz: int
    state: bytes


class MotionEnv:
    """Single actor. One action spans a specified number of seconds, or one frame."""

    def __init__(
        self, character="Munin", *, hz=60, settings=DEFAULT_SETTINGS, catalog: Catalog | None = None
    ):
        if not isinstance(hz, int) or not 4 <= hz <= 1000:
            raise ValueError("hz 需为 4 到 1000 的整数")
        self.hz, self.settings = hz, settings
        self.catalog = catalog or get_catalog()
        self._native = library()
        self._state = State()
        self.reset(character)

    @property
    def character(self):
        return self.catalog.names[self.character_id]

    @property
    def state(self):
        return State.from_buffer_copy(self._state)

    @property
    def capsule(self):
        return self.catalog.capsule(self.character_id, self.settings)

    def reset(
        self,
        character=None,
        *,
        position=(0.0, 0.0, 0.0),
        character_yaw=0.0,
        camera_yaw=0.0,
        camera_pitch=0.0,
        gait="Run",
        camera_idle=0.0,
        velocity=(0.0, 0.0),
    ):
        x, y, z = position
        vx, vy = velocity
        if (
            not all(
                map(
                    math.isfinite,
                    (x, y, z, vx, vy, character_yaw, camera_yaw, camera_pitch, camera_idle),
                )
            )
            or math.hypot(vx, vy) > 1.0e6
        ):
            raise ValueError("初始位姿必须是有限值")
        if (
            camera_idle < 0
            or not self.settings.pitch_min <= camera_pitch <= self.settings.pitch_max
        ):
            raise ValueError("镜头俯仰或空闲时间超出范围")
        idx = _mode(gait)
        pid = self.character_id if character is None else self.catalog.resolve(character)
        cfg = self.catalog.config(pid, self.settings)
        self.character_id, self._config = pid, cfg
        self._state = State(
            x=x,
            y=y,
            z=z,
            vx=vx,
            vy=vy,
            speed=math.hypot(vx, vy),
            character_yaw=_wrap(character_yaw),
            camera_yaw=_wrap(camera_yaw),
            camera_pitch=camera_pitch,
            input_yaw=_wrap(character_yaw),
            gait=idx,
            camera_mode=int(idx == 2),
            yaw_timer=camera_idle,
            pitch_timer=camera_idle,
            yaw_idle=camera_idle,
            pitch_idle=camera_idle,
        )
        return self.state

    def switch(self, character):
        """Change profile at the next frame boundary while retaining pose and momentum."""
        pid = self.catalog.resolve(character)
        self._config = self.catalog.config(pid, self.settings)
        self.character_id = pid
        return self.state

    def snapshot(self):
        return Snapshot(
            self.character_id, self.catalog.fingerprint, self.settings, self.hz, bytes(self._state)
        )

    def restore(self, snapshot: Snapshot):
        if (
            snapshot.hz != self.hz
            or snapshot.data_fingerprint != self.catalog.fingerprint
            or snapshot.settings != self.settings
            or len(snapshot.state) != ct.sizeof(State)
        ):
            raise ValueError("快照的帧率、配置、数据版本或格式不匹配")
        self.switch(snapshot.character_id)
        self._state = State.from_buffer_copy(snapshot.state)
        return self.state

    def _advance(self, action, dt, count, record):
        out = (State * count)() if record else None
        if self._native.sm_advance(
            ct.byref(self._config), ct.byref(self._state), ct.byref(action), dt, count, out
        ):
            raise ValueError("输入无效，请检查方向、镜头增量、活动强度和帧时间")
        return out

    def step(
        self,
        forward=0.0,
        right=0.0,
        camera_dx=0.0,
        camera_dy=0.0,
        *,
        duration=None,
        gait="Run",
        look_activity=None,
        record=False,
    ):
        """Angles are total yaw and pitch deltas in degrees, evenly spread over the interval.

        For a nonintegral duration the final frame is a shorter physical tick.
        record=True returns every state after its tick. Otherwise only the last is copied.
        """
        duration = 1 / self.hz if duration is None else float(duration)
        if not math.isfinite(duration) or not 1e-6 <= duration <= 3600:
            raise ValueError("单个动作时长必须在 1 微秒和 3600 秒之间")
        dt = 1 / self.hz
        frames = duration * self.hz
        n = int(frames)
        if abs(frames - round(frames)) < 1e-9:
            n, tail = round(frames), 0
        else:
            tail = duration - n * dt
            if tail < 1e-6:
                raise ValueError("末帧短于 1 微秒，请对齐帧时间")
        strength = (
            (2.0 if camera_dx or camera_dy else 0.0)
            if look_activity is None
            else float(look_activity)
        )
        if record and n > 1_000_000:
            raise ValueError("请分段记录超过 100 万帧的动作")
        mode = _mode(gait)
        track = []
        for count, tick in ((n, dt), (1 if tail else 0, tail)):
            if count:
                ratio = tick / duration
                a = Action(forward, right, camera_dx * ratio, camera_dy * ratio, strength, mode)
                states = self._advance(a, tick, count, record)
                if record:
                    track.extend(states)
        return track if record else self.state

    def step_dt(
        self,
        dt,
        forward=0.0,
        right=0.0,
        camera_dx=0.0,
        camera_dy=0.0,
        *,
        gait="Run",
        look_activity=None,
    ):
        """One variable-time source frame, without resampling. Intended for trace replay."""
        strength = (
            (2.0 if camera_dx or camera_dy else 0.0)
            if look_activity is None
            else float(look_activity)
        )
        self._advance(
            Action(forward, right, camera_dx, camera_dy, strength, _mode(gait)), dt, 1, False
        )
        return self.state

    def press(self, keys, duration, **kwargs):
        return self.step(*key_axes(keys), duration=duration, **kwargs)

    def wait(self, duration, **kwargs):
        return self.step(duration=duration, **kwargs)

    def move_camera(self, yaw=0.0, pitch=0.0, **kwargs):
        """Look while advancing time. Pass forward/right to keep moving during a look."""
        return self.step(camera_dx=yaw, camera_dy=pitch, **kwargs)

    def mouse(self, dx, dy, **kwargs):
        return self.move_camera(
            dx * self.settings.yaw_per_count, dy * self.settings.pitch_per_count, **kwargs
        )
