"""PC main-world pin inventory and unlocking."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.pin_unlock import unlock_pins


@action_info(name="unlock_fast_travel", public=False, timeout=None,
             description="盘点主世界普通思维图钉，利用已开启的免费图钉和步行逐点解锁。遇敌、按 Esc 或无法确认实时状态时停止。")
@requires_services(adapter="bridge_adapter", config="core/config")
def unlock_fast_travel(adapter, config, observe_only=False):
    resolved = resolve_runtime_config(config)
    required = ("background_keyboard", "background_movement", "background_camera")
    if resolved.provider != "bridge" or any(resolved.input.windows.get(k) is not True for k in required):
        raise TargetRuntimeError("pin_config", "图钉任务需要白银之城桥接、后台键盘、移动和镜头。")
    with closing(adapter.open_session(resolved)) as session:
        return unlock_pins(session, observe_only=observe_only)
