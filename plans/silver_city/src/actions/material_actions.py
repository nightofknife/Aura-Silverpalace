"""Selectable main-world materials."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.material_collection import collect


@action_info(name="collect_materials", public=False, timeout=None,
             description="采集主世界勾选的材料。数量为本次最低新增量，0 表示清采。")
@requires_services(adapter="bridge_adapter", config="core/config")
def collect_materials(adapter, config, mistletoe=False, mistletoe_count=0, sand=False, sand_count=0,
                      core=False, core_count=0, snail=False, snail_count=0):
    choices = [(41030001, mistletoe, mistletoe_count), (41030002, sand, sand_count),
               (41030003, core, core_count), (41030004, snail, snail_count)]
    if any(type(enabled) is not bool for _, enabled, _ in choices):
        raise ValueError("材料选项必须是布尔值")
    targets = {item: count for item, enabled, count in choices if enabled}
    if not targets:
        raise ValueError("请选择至少一种材料。")
    with closing(adapter.open_session(resolve_runtime_config(config))) as session:
        progress = collect(session, targets)
    missing = [f"{name}还差 {row['shortage']} 个" for name, row in progress["materials"].items()
               if row["target"] and row["shortage"]]
    if missing:
        raise TargetRuntimeError("material_shortage", "本次采集未达标，" + "，".join(missing),
                                 {"progress": progress})
    return progress
