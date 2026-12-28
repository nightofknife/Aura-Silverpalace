"""Selectable main-world materials."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.material_collection import collect, inspect_materials, select_targets


@action_info(name="collect_materials", public=False, timeout=None,
             description="采集主世界勾选的材料。数量为本次最低新增量，0 表示清采。")
@requires_services(adapter="bridge_adapter", config="core/config")
def collect_materials(adapter, config, mistletoe=False, mistletoe_count=0, sand=False, sand_count=0,
                      core=False, core_count=0, snail=False, snail_count=0, preview=False):
    if type(preview) is not bool:
        raise ValueError("只检查必须是布尔值。")
    targets = select_targets(dict(mistletoe=mistletoe, mistletoe_count=mistletoe_count,
                                  sand=sand, sand_count=sand_count, core=core, core_count=core_count,
                                  snail=snail, snail_count=snail_count))
    with closing(adapter.open_session(resolve_runtime_config(config))) as session:
        if preview:
            return inspect_materials(session, targets)
        progress = collect(session, targets)
    missing = [f"{name}还差 {row['shortage']} 个" for name, row in progress["materials"].items()
               if row["target"] and row["shortage"]]
    if missing:
        raise TargetRuntimeError("material_shortage", "本次采集未达标，" + "，".join(missing),
                                 {"progress": progress})
    return progress
