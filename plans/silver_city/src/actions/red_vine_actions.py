"""Red vine activity entry point."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.background_window import SilverCityWindow
from ..services.red_vine.modes import RedVineTask


@action_info(name="red_vine", public=False,
             description="红藤秘弈自动通关并跳过奖励，或按关卡和次数领取竞秘奖励。")
@requires_services(config="core/config")
def red_vine(config, mode="通关模式", stage=101, times=1, copies=1):
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("red_vine_invalid", "需要白银之城桥接器。")
    target = SilverCityWindow.create(resolved.target)
    return RedVineTask(target).run(mode, stage, times, copies)
