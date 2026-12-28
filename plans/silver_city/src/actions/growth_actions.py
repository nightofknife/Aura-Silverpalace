"""Character growth task entry."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.growth.service import run_growth


@action_info(name="growth_plan", public=False, timeout=3600,
             description="读取角色与仓库，按优先级规划或使用现有材料升级和突破。")
@requires_services(config="core/config")
def growth_plan(config, mode="inspect", goals="", max_coins=0, max_stamina=0, coin_source="auto"):
    return run_growth(resolve_runtime_config(config), mode, goals, max_coins=max_coins,
                      max_stamina=max_stamina, coin_source=coin_source)
