"""One explicitly addressed gesture on the existing Silver Palace pointer service."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.virtual_pointer import PointerGesture


@action_info(name="background_button", public=False, timeout=15,
             description="只调用指定客户区坐标下的无障碍按钮，不切换到虚拟指针。")
@requires_services(adapter="bridge_adapter", config="core/config")
def background_button(adapter, config, x, y):
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("bridge_target_invalid", "This task requires the Silver Palace bridge.")
    with closing(adapter.open_session(resolved)) as session:
        session.accessible_click(x, y)
    return True


@action_info(name="background_pointer", public=False, timeout=30,
             description="在游戏客户区查命中、更新虚拟位置、单击或拖动一次。返回输入回执，业务结果需另行确认。")
@requires_services(adapter="bridge_adapter", config="core/config")
def background_pointer(adapter, config, operation, x, y, end_x=None, end_y=None, button="left",
                       hold_ms=60, duration_ms=300, expected_width=None, expected_height=None):
    gesture = PointerGesture(operation, x, y, end_x, end_y, button, hold_ms, duration_ms)
    size = None
    if expected_width is not None or expected_height is not None:
        size = (expected_width, expected_height)
        if not all(type(n) is int and n > 0 for n in size):
            raise TargetRuntimeError("pointer_invalid", "Provide both expected dimensions as positive integers.")
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("pointer_target_invalid", "This task requires the Silver Palace bridge.")
    with closing(adapter.open_session(resolved)) as session:
        return session.pointer(gesture, expected_size=size)
