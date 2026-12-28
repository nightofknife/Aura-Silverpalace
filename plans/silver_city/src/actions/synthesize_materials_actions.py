"""Aura entry for material synthesis."""
import json

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.synthesize_materials import run_synthesize_materials


def _mapping(value):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("物品编号重复")
        return data

    if isinstance(value, str):
        value = json.loads(value, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("请提供物品编号到数量的 JSON 对象")
    return value


@action_info(name="synthesize_materials", public=False, timeout=3600,
             description="按本次净新增量逐级合成材料，默认只预览。")
@requires_services(config="core/config")
def synthesize_materials(config, targets="", preview=True, budget=""):
    limits = None if budget in ("", None) else _mapping(budget)
    return run_synthesize_materials(resolve_runtime_config(config), _mapping(targets),
                                    preview=preview, budget=limits)
