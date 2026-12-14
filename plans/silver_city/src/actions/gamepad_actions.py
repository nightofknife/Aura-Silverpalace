from contextlib import closing

from packages.aura_core.api import action_info, requires_services

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.background_gamepad import validate_request


@action_info(name="background_gamepad", public=False, timeout=15,
             description="显式授权后，向后台游戏尝试一次手柄操作，随后释放并断开系统级手柄。")
@requires_services(adapter="bridge_adapter", config="core/config")
def background_gamepad(adapter, config, button, allow_system_gamepad=False):
    key = validate_request(button, allow_system_gamepad)
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("gamepad_target_invalid", "This task requires the Silver Palace bridge.")
    with closing(adapter.open_session(resolved)) as session:
        return session.tap_gamepad(key, allow_system_gamepad=allow_system_gamepad)
