"""Daily rewards task entry."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.daily_rewards import run_rewards


@action_info(name="daily_rewards", public=False, timeout=3600,
             description="按指定的大类和子项顺序检查或执行日常奖励。购买地产默认开启，会使用证券和古董币。")
@requires_services(config="core/config")
def daily_rewards(config, daily=True, battle_pass=True, property_income=True, preview=False, buy_property=True,
                  income=True, dispatch=True, mission=True, tier=True, events=True, levels=True,
                  group_order="property_income,daily,battle_pass", property_order="income,dispatch,buy_property",
                  daily_order="mission,tier", battle_pass_order="events,levels"):
    return run_rewards(resolve_runtime_config(config), daily=daily, battle_pass=battle_pass,
                       property_income=property_income, preview=preview, buy_property=buy_property,
                       income=income, dispatch=dispatch, mission=mission, tier=tier, events=events, levels=levels,
                       group_order=group_order, property_order=property_order, daily_order=daily_order,
                       battle_pass_order=battle_pass_order)
