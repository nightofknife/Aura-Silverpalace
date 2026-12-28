# 养成资源任务

从 PC 中文键鼠界面的大世界自由活动状态开始。游戏窗口失焦且未最小化，已连接本机桥接。六种来源都默认预览，正常结束后回到大世界。材料目标是本次需要新增的数量，不是仓库最终数量。不得把 0 传给采集接口表示清采。

## 规划器接入

[角色养成](pc-character-growth.md) 的 `plan` 会返回 `resource_requests`，列出当前库存可执行步骤结束后推进下一阶段的候选来源。多个来源可能填补同一个缺口。调用方应按策略选择一项，核对返回结果并刷新计划，不能把所有候选顺次提交。角色 `execute` 默认只消耗已有库存，指定古董币上限后可自动购买缺料。

```python
from plans.silver_city.src.services.growth.service import run_growth
from plans.silver_city.src.services.growth.resources import run_resource_task

# config 是 resolve_runtime_config 的结果，示例只读和预览。
report = run_growth(config, "plan", "1502=40 1501=50")
requests = report["resource_requests"]
if "convert_materials" in requests:
    preview = run_resource_task(config, "convert_materials", **requests["convert_materials"])
    print(preview["status"], preview["preview_cost"])
```

- `run_resource_task(config, source, **request)` 每次调用一种来源。所有预览不提交消费或领奖。只有明确传入布尔值 `preview=False` 才执行。
- `status` 取 `preview`、`completed`、`partial` 或 `blocked`。`reason` 表示停止原因。查看 `gained`、`spent`、`remaining` 及副本的 `remaining_xp` 核对实际进度。奖励的物品增量只统计养成库存，具体奖励回执见 `details.groups`。
- `returned_to_world` 必须为真才能接下一项任务。出现异常、未知回执或返回失败时中止链路，重新核对游戏状态。不要重试未确认的提交。
- 三个菜单任务返回 `preview_cost`，物品 ID 映射到消耗数量。转化、合成和商店各自保留按账号区分的待确认记录。预算约束见下表。

| Python 来源 | Aura 任务 | 支持的目标及预算 |
|---|---|---|
| `daily_rewards` | `growth_resources` | `groups` 可选 `property_income`、`daily`、`battle_pass`，默认三类。Aura 使用对应布尔开关 |
| `collect_materials` | `growth_resources` | 41030001 至 41030004，数量为正。先检查点位，再调用既有采集服务 |
| `farm_dungeon_materials` | `growth_resources` | 盎司 1、七种原液 11740001 至 11740007、四种经验书 11201001 至 11201004，或用 `target_xp` 指定经验点数。精力预算 `budget={770003: 90}` |
| [convert_materials](pc-convert-materials.md) | `convert_materials` | 按 1 比 1 分配标准聚合原液 14300001，多个目标共用一份库存 |
| [synthesize_materials](pc-synthesize-materials.md) | `synthesize_materials` | 五类敌人材料逐级 3 合 1。多级计划预览核对首步，列出全部预计消耗。显式预算包含中间材料的再次投入 |
| [shop_exchange](pc-shop-exchange.md) | `shop_exchange` | 商店 302，按整份向上取整并核对价格、余量。执行必须提供古董币总预算，例如 `budget={21100008: 1600}` |

## Aura 调用

四个任务都在「角色」分类，结果统一放在 `progress`。物品编号与数量使用 JSON 对象文本，直接在表单中输入如 `{"41030001":3}`。以下 PowerShell 7 示例均为预览。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py cli.py run silver_city tasks:growth_resources.yaml --inputs '{"source":"daily_rewards","preview":true}'
& $py cli.py run silver_city tasks:growth_resources.yaml --inputs '{"source":"collect_materials","targets":"{\"41030001\":3}","preview":true}'
& $py cli.py run silver_city tasks:growth_resources.yaml --inputs '{"source":"farm_dungeon_materials","target_xp":50000,"max_energy":90,"reserve_energy":30,"preview":true}'
```

既有的独立任务保留原参数。尤其是旧版 `daily_rewards.yaml` 默认实际领取，而新入口 `growth_resources.yaml` 默认预览。第一次加载侦探行令前如果只能读到赛季，会报告尚未加载。实际领取模式进入通行证页面后重新检查，无法核实则停止。

## 地形依赖

菜单任务无需寻路。采集和材料副本即使没有地形也可以预览。查看 `details.spots` 中的可采、已采、未解锁和未知点位数量，或 `details.stages` 中的关卡开放状态。缺少地图时返回 `navigation_missing` 和 `details.missing_files`，不会进入副本或扣费。补齐 V9 地图和配套数据后使用原有路线服务，野外采集还需要碰撞几何数据。

副本逐份领取，每份 30 精力。Aura 参数 `max_energy` 默认为 0，`reserve_energy` 指定至少保留多少精力。`difficulty` 为 1 至 6，0 对应 Python 的 `highest_unlocked`，实际难度在游戏选阶时核对。每场核对关卡、扣费、奖励和库存，凑齐目标或未产生目标增量时停止。不会自动补充精力。
