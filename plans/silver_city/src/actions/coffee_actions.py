"""Coffee workshop task entry."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.coffee_modes import CoffeeTask
from ..services.coffee_workshop import Workshop


@action_info(name="coffee_workshop", public=False,
             description="后台补齐日常营业目标、循环领取指定关卡奖励或挑战峰值营业。")
@requires_services(config="core/config")
def coffee_workshop(config, mode="自动打关", stage=1, times=1, metric="单量", target=100, settlement="退出"):
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("coffee_invalid", "需要白银之城桥接器。")
    return CoffeeTask(Workshop.from_config(resolved)).run(mode, stage, times, metric, target, settlement)
