"""Daily rewards task entry."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.daily_rewards import run_rewards


@action_info(name="daily_rewards", public=False, timeout=180,
             description="检查或收取日常活跃奖励、通行证等级奖励及房产投资收益。")
@requires_services(config="core/config")
def daily_rewards(config, daily=True, battle_pass=True, property_income=True, preview=False):
    return run_rewards(resolve_runtime_config(config), daily=daily, battle_pass=battle_pass,
                       property_income=property_income, preview=preview)
