"""Public task boundary for automatic daily play."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.auto_play.service import run_auto_play


@action_info(name="auto_play", public=False,
             description="按角色目标自动养成并备料，分配精力和行程，收取奖励并按设置购买地产。默认只计算。")
@requires_services(config="core/config")
def auto_play(config, mode="plan", goals="", use_saved=False, games="auto", coffee_min=0, vine_min=0,
              reserve_energy=0, buy_property=True, confirmed=False, category="", stage="", difficulty=0,
              target=0, multiplier=2, max_energy=0, auto_parry=True, auto_dodge=True, auto_skill=True,
              auto_ultimate=True, mistletoe=0, sand=0, core=0, snail=0):
    return run_auto_play(resolve_runtime_config(config), mode, goals=goals, use_saved=use_saved,
                         games=games, coffee_min=coffee_min, vine_min=vine_min, reserve_energy=reserve_energy,
                         buy_property=buy_property, confirmed=confirmed, category=category, stage=stage,
                         difficulty=difficulty, target=target, multiplier=multiplier, max_energy=max_energy,
                         auto_parry=auto_parry, auto_dodge=auto_dodge, auto_skill=auto_skill,
                         auto_ultimate=auto_ultimate, mistletoe=mistletoe, sand=sand, core=core, snail=snail)
