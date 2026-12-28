"""World resource adapters for existing silver_city tasks."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.growth.resources import run_growth_resources


@action_info(name="growth_resources", public=False, timeout=3600,
             description="按物品新增量调用日常奖励、采集、狩猎或材料历练，默认只预览。")
@requires_services(config="core/config")
def growth_resources(config, source="daily_rewards", targets="", target_xp=0, preview=True,
                     max_energy=0, reserve_energy=0, difficulty=0, daily=True, battle_pass=True,
                     property_income=True, max_hunts=12, max_reviews=0):
    if not all(type(x) is bool for x in (daily, battle_pass, property_income)):
        raise ValueError("奖励开关必须为布尔值")
    if not all(type(x) is int and x >= 0 for x in (max_energy, difficulty)):
        raise ValueError("精力和难度必须为非负整数")
    groups = [k for k, enabled in (("daily", daily), ("battle_pass", battle_pass),
                                   ("property_income", property_income)) if enabled]
    return run_growth_resources(resolve_runtime_config(config), source, {} if targets == "" else targets,
                                target_xp=target_xp, preview=preview, budget={770003: max_energy} if max_energy else {},
                                reserve_energy=reserve_energy, difficulty=difficulty or None, groups=groups,
                                max_hunts=max_hunts, max_reviews=max_reviews)
