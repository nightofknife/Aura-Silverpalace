# 养成资源任务

从 PC 中文键鼠界面的大世界自由活动状态开始。游戏窗口失焦且未最小化，已连接本机桥接。八种来源都默认预览，正常结束后回到大世界。材料目标用本次需要新增的数量。采集和狩猎接口都只接受正整数目标。

## 规划器接入

[角色养成](pc-character-growth.md) 的 `plan` 会返回 `resource_requests`，列出候选来源。多个来源可能填补同一个缺口。若要自动选择，在 `growth_plan` 中开启 `auto_supply`。规划返回 `next_supply`，执行时每次只派发一项，再按已核对的角色和库存重算计划。缺料时领取免费奖励需要单独开启 `claim_rewards`。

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
| `hunt_materials` | `growth_resources` | 五系四档野怪材料。按新增数量收集。上限 `max_hunts` 默认 12 组，0 禁用 |
| `farm_dungeon_materials` | `growth_resources` | 盎司 1、七种原液 11740001 至 11740007、四种经验书 11201001 至 11201004、六系手法书，或用 `target_xp` 指定经验点数。精力预算 `budget={770003: 90}` |
| `farm_case_review` | `growth_resources` | 「告别与焚毁」20201，目标为不灭的淬火链剑 11300001。每份 60 精力和 1 次周次数。`max_reviews` 默认 0，最高 3 |
| [convert_materials](pc-convert-materials.md) | `convert_materials` | 标准聚合原液 14300001 转化为精馏原液，故事的脉络 14300002 转化为六系本能。两类按各自库存与预算 1 比 1 转化 |
| [synthesize_materials](pc-synthesize-materials.md) | `synthesize_materials` | 五系敌人材料、六系手法书逐级 3 合 1。预览核对首步，列出全部预计消耗。显式预算包含中间材料的再次投入 |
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

## 狩猎与手法积累

狩猎用 [野怪图鉴](../plans/silver_city/data/hunt-atlas/clusters.json) 的普通候选组。预览只查询候选和冷却。执行时优先在场怪组，可从已解锁的免费传送点接近未加载区域。追踪当前实体，核对战斗中按 UID 去重的敌人、目标组冷却和背包增量。独立任务以目标档位的实际掉落为准。统一养成流程会在低档原料够合成时提前结束狩猎，再调用合成。世界等级、时段、天气和冷却都会影响可用怪组。独立狩猎的第三、第四档直接掉落分别要求世界等级 3 和 6。未加载区域出发前先验证步行路线，最多对照四个就近的免费传送点。路线可达仍须现场确认怪组。

手法积累使用材料指引表中的关卡组 20301 至 20306。按顺序对应英雄、护卫、凶手、亡者、救星、证人。每系四档分别为本能、心得、历练、传承。填写物品编号，例如凶手的本能 `11403001`。养成模式按所有可用档位重算缺口。每次领一份，即使本次掉落未填满目标也会重新规划。高级材料不能反向拆解。

统一养成在精力足够、功能已开放、手法关卡入口尚未发现时可探访入口。只比较步行与已解锁的免费传送点，按完整导航预览检查升跃、下降和地面路段。到达后重新核对关卡开放状态。若途中库存变化，先重新规划。独立预览不触发移动。

## 重案回顾

[重案回顾](pc-daily-preparation.md)使用独立的周次数上限，并与普通历练共用精力预算。统一养成默认关闭，启用后只在缺少 11300001 时逐份挑战「告别与焚毁」二阶。独立资源任务可另选 1 至 6 阶，0 使用二阶。每场核对关卡、难度、精力、周次数减少以及材料入账。没有目标增量就停止。只关闭核对过的选阶页和历练目录，未知弹窗保留待核对。「永恒与瞬息」只支持关卡导航。

## 地形依赖

菜单任务无需寻路。采集和材料副本即使没有地形也可以预览。查看 `details.spots` 中的可采、已采、未解锁和未知点位数量，或 `details.stages` 中的关卡开放状态。缺少地图时返回 `navigation_missing` 和 `details.missing_files`，不会进入副本或扣费。野外采集使用已连接的 AuraHost 和 V9 行走器。对应地图修订的[采集数据包](../plans/silver_city/data/collection-atlas/README.md)提供区域连通和视线判断所需的数据。

普通历练逐份领取，每份 30 精力。Aura 参数 `max_energy` 默认为 0，`reserve_energy` 指定至少保留多少精力。`difficulty` 为 1 至 6，0 对应 Python 的 `highest_unlocked`，实际难度在游戏选阶时核对。每场核对关卡、扣费、奖励和库存，凑齐目标或未产生目标增量时停止。不会自动补充精力。
