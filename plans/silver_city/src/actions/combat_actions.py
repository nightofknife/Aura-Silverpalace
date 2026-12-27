"""Aura entries for defensive reactions and single-character combat."""
from datetime import datetime
from pathlib import Path

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.logging.log_session import get_log_session
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.background_window import SilverCityWindow
from ..services.combat import DefenseOptions, SoloOptions, run_combat


@action_info(name="auto_defense", public=False,
             description="根据敌人预警和接近距离自动格挡、闪避或打断。可独立开关，支持只读观察。")
@requires_services(config="core/config")
def auto_defense(config, duration_s=90, auto_parry=True, auto_dodge=True, auto_interrupt=True,
                 observe_only=False, record=False):
    options = DefenseOptions(auto_parry, auto_dodge, auto_interrupt)
    return _run(config, options, duration_s, observe_only, record, "defense")


@action_info(name="auto_combat", public=False,
             description="当前角色自动追击、释放技能和绝技、普攻，优先响应格挡和闪避。不切人。")
@requires_services(config="core/config")
def auto_combat(config, duration_s=300, auto_parry=True, auto_dodge=True, auto_skill=True,
                auto_ultimate=True, reach_cm=200, observe_only=False, record=False):
    options = SoloOptions(auto_parry, auto_dodge, auto_skill, auto_ultimate, reach_cm)
    return _run(config, options, duration_s, observe_only, record, "solo")


def _run(config, options, duration_s, observe_only, record, name):
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge" or type(record) is not bool:
        raise TargetRuntimeError("combat_invalid", "请检查白银之城桥接和战斗参数。")
    if isinstance(options, SoloOptions) and not observe_only and any(
            resolved.input.windows.get(k) is not True for k in ("background_keyboard", "background_movement")):
        raise TargetRuntimeError("combat_invalid", "追击需要启用后台键盘和角色移动。")
    target = SilverCityWindow.create(resolved.target)
    if not record:
        return run_combat(target, options, duration_s=duration_s, observe_only=observe_only)
    session = get_log_session()
    directory = (session.root if session else Path("logs")) / "silver_city" / "combat"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / datetime.now().strftime(f"{name}-%Y%m%d-%H%M%S-%f.jsonl")
    result = run_combat(target, options, duration_s=duration_s, observe_only=observe_only, log_path=path)
    return dict(result, log_path=str(path))
