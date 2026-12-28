"""Aura task wrapper for material conversion."""
import json

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.convert_materials import run_convert_materials


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("物品 ID 重复")
    return result


def _mapping(value):
    if isinstance(value, str):
        value = json.loads(value, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("请输入物品 ID 到数量的 JSON 对象")
    return value


@action_info(name="convert_materials", public=False, timeout=None,
             description="从大世界进入材料转化，按新增数量预览或消耗标准聚合原液。")
@requires_services(config="core/config")
def convert_materials(config, targets="", preview=True, budget=""):
    return run_convert_materials(resolve_runtime_config(config), _mapping(targets), preview=preview,
                                 budget=None if budget == "" else _mapping(budget))
