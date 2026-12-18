"""Finite, read-only observations. The streaming CLI uses the same sampler."""
import os

from packages.aura_core.api import action_info
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ..services.info_controller import MockInfoController
from ..services.motion_reader import MockMotionReader, MotionReader
from ..services.motion_sampler import MotionSampler, validate_sampling


def build_motion_sampler(*, pid=None, timeout_ms=250, mock=None, interaction=False):
    if mock is not None:
        return MotionSampler(MockMotionReader(mock, interaction=interaction), source="mock")
    return MotionSampler(MotionReader(pid, timeout_ms=timeout_ms, interaction=interaction))


@action_info(name="silver_motion_state", public=False, read_only=True, timeout=25,
             description="实时采样角色位姿、三轴速度、接地、移动模式和输入限制。只读取当前状态，不发送游戏输入。")
def silver_motion_state(hz=20, duration_ms=1000, include_samples=False):
    validate_sampling(hz, duration_ms)
    if duration_ms is None or duration_ms > 15000 or type(include_samples) is not bool:
        raise TargetRuntimeError("motion_invalid", "Expected a collection of 100–15000 ms and boolean options.")
    backend = os.environ.get("AURA_INFO_BACKEND", "hook").strip().lower()
    pid = os.environ.get("AURA_INFO_PID", "").strip()
    if backend not in ("mock", "hook") or (pid and (not pid.isdecimal() or int(pid) <= 0)):
        raise TargetRuntimeError("motion_invalid", "Invalid info backend or PID.")
    mock = MockInfoController() if backend == "mock" else None
    sampler = build_motion_sampler(pid=int(pid) if pid else None, mock=mock)
    return sampler.collect(hz=hz, duration_ms=duration_ms, include_samples=include_samples)
