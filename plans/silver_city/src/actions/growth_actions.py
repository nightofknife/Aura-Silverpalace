"""Character growth task entry."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.growth.service import run_growth


@action_info(name="growth_plan", public=False, timeout=3600,
             description="按优先级规划等级、突破和技能，可自动领取、采集、狩猎、加工、历练或购买缺料。")
@requires_services(config="core/config")
def growth_plan(config, mode="inspect", goals="", max_coins=0, max_stamina=0, coin_source="auto",
                auto_supply=False, max_energy=0, reserve_energy=0, max_hunts=12, claim_rewards=False,
                skills="", max_reviews=0):
    return run_growth(resolve_runtime_config(config), mode, goals, max_coins=max_coins,
                      max_stamina=max_stamina, coin_source=coin_source, auto_supply=auto_supply,
                      max_energy=max_energy, reserve_energy=reserve_energy, max_hunts=max_hunts,
                      claim_rewards=claim_rewards, skills=skills, max_reviews=max_reviews)
