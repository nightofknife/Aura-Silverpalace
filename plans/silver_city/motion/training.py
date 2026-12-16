"""Optional NumPy batch interface. One immutable character profile per batch."""

from __future__ import annotations

import ctypes as ct

import numpy as np

from ._native import Action, State, library
from .catalog import DEFAULT_SETTINGS, get_catalog
from .engine import MotionEnv

STATE_FIELDS = tuple(k for k, _ in State._fields_)
COL = {k: i for i, k in enumerate(STATE_FIELDS)}


class MotionBatch:
    """Actions are rows [forward, right, yaw_deg, pitch_deg, look_activity, gait_index].

    Angles are totals across the frame skip. The result is a read-only view valid until
    the next call. A copy is required to hold observations for more than one step.
    """

    def __init__(
        self, count, character="Munin", hz=60, skip=6, settings=DEFAULT_SETTINGS, catalog=None
    ):
        if not isinstance(count, int) or count < 1 or count > 1_000_000:
            raise ValueError("count 必须是 1 至 1000000 的整数")
        if not isinstance(skip, int) or not 1 <= skip <= 10000:
            raise ValueError("skip 必须是 1 至 10000 的整数")
        self.count = count
        self.skip = skip
        self._one = MotionEnv(character, hz=hz, settings=settings, catalog=catalog or get_catalog())
        self.dt = 1 / hz
        self._state = np.empty((count, len(STATE_FIELDS)), dtype=np.float64)
        self._actions = np.empty((count, 6), dtype=np.float64)
        self._states_ptr = self._state.ctypes.data_as(ct.POINTER(State))
        self._actions_ptr = self._actions.ctypes.data_as(ct.POINTER(Action))
        self._advance = library().sm_batch
        self.reset()

    def view(self):
        v = self._state.view()
        v.flags.writeable = False
        return v

    def reset(self, indices=None, *, xy=None, yaw=None, **kwargs):
        """Optional per-actor XY positions and camera yaw. Indices may be a boolean mask."""
        if "character" in kwargs and indices is not None:
            raise ValueError("单批只使用一种角色。切换角色时请重置整个批次")
        rows = slice(None) if indices is None else indices
        selected_shape = self._state[rows, COL["frame"]].shape
        if xy is not None:
            xy = np.asarray(xy, dtype=np.float64)
            if not np.isfinite(xy).all() or xy.ndim < 1 or xy.shape[-1] != 2:
                raise ValueError("xy 必须为有限的二维坐标")
            xy = np.broadcast_to(xy, selected_shape + (2,))
        if yaw is not None:
            yaw = np.asarray(yaw, dtype=np.float64)
            if not np.isfinite(yaw).all():
                raise ValueError("yaw 不能含非有限值")
            yaw = np.broadcast_to(yaw, selected_shape)
        base = self._one.reset(**kwargs)
        self._state[rows] = np.frombuffer(bytes(base), dtype=np.float64)
        if xy is not None:
            self._state[rows, COL["x"] : COL["y"] + 1] = xy
        if yaw is not None:
            self._state[rows, COL["camera_yaw"]] = (yaw + 180) % 360 - 180
        return self.view()

    def step(self, actions):
        a = np.asarray(actions)
        if a.shape != self._actions.shape:
            raise ValueError(f"actions 形状应为 {self._actions.shape}")
        np.copyto(self._actions, a, casting="same_kind")
        self._actions[:, 2:4] /= self.skip
        if self._advance(
            ct.byref(self._one._config),
            self._states_ptr,
            self._actions_ptr,
            self.dt,
            self.skip,
            self.count,
        ):
            raise ValueError("批量动作无效，检查方向范围、活动强度、角度和步态编号")
        return self.view()
