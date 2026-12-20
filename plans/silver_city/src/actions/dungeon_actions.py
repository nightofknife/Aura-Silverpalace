"""Aura entry for the PC detective guide."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.daily_preparation import run_daily
from ..services.dungeon_navigation import navigate_dungeon


@action_info(name="dungeon_navigation", public=False, timeout=100,
             description="打开历练目录，按名称或关卡组编号导航到入口。目标留空时仅列出目录。")
@requires_services(adapter="bridge_adapter", config="core/config")
def dungeon_navigation(adapter, config, target=""):
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("dungeon_invalid", "请使用白银之城桥接。")
    with closing(adapter.open_session(resolved)) as session:
        return navigate_dungeon(session, target)


@action_info(name="daily_preparation", public=False, timeout=520,
             description="按分类传送到大世界历练关卡，寻路交互、挑战一阶、自动战斗并按指定倍率领奖后退出。")
@requires_services(adapter="bridge_adapter", config="core/config")
def daily_preparation(adapter, config, stage="实战锻炼", multiplier=1, category="日常筹备"):
    resolved = resolve_runtime_config(config)
    required = ("background_keyboard", "background_movement", "background_camera")
    if resolved.provider != "bridge" or any(resolved.input.windows.get(k) is not True for k in required):
        raise TargetRuntimeError("daily_config", "大世界历练需要白银之城桥接、后台键盘、移动和镜头。")
    with closing(adapter.open_session(resolved)) as session:
        return run_daily(session, stage, multiplier, category=category)
