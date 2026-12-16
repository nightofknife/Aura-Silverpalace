"""Background world camera action with measured final angles."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.camera_controller import Turn


@action_info(name="background_camera", public=False, timeout=45,
             description="后台按相对角度、世界朝向或目标 XY 转动镜头，停稳后回读实际角度和角色位置。")
@requires_services(adapter="bridge_adapter", config="core/config")
def background_camera(adapter, config, mode="relative", yaw=None, pitch=None, x=None, y=None,
                      tolerance=.35, timeout_ms=12000, auto_release_alt=True):
    goal = Turn(mode=mode, yaw=yaw, pitch=pitch, x=x, y=y, tolerance=tolerance, timeout_ms=timeout_ms)
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("camera_target_invalid", "Camera control requires the Silver City bridge.")
    with closing(adapter.open_session(resolved)) as session:
        return session.turn_camera(goal, auto_release_alt=auto_release_alt)
