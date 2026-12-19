# 白银之城主世界离线导航

[PC 按实际通行时间选路](navigation-fastest.md) 提供 `FastestPlanner`。它以相同的世界 XYZ 输入比较不同通道和装置组合，使用当前移动网络和 PC 模拟器预测到达时间。

PC 1.0.0.28 优先参考 [v7 宽路规划及实机回执](navigation-railings.md)。[v6 碰撞与居中策略](navigation-stable.md)及下方 1.0.0.25 的路线编号和耗时仅供历史对照。

[设备导航与自动互动](navigation-device-travel.md)已接通 PC 快速上升与快速下降。用 `rapid_ascents="observed"` 和 `rapid_descents="observed"` 预览已实测方向，各自也可选择 `"estimated"` 纳入估算方向。指定设备或按步行距离选择可达入口时用 `nav.plan_device`，实机执行使用 `session.navigate_device`。移动中选中对应可用目标后直接复核按 F，落地后从实际脚底规划下一段。

线性钩锁使用[独立的双向端点索引](navigation-spline-hooks.md)。v7 可选用 `spline_hooks="observed"` 规划已实测方向，或 `"estimated"` 同时比较估算方向。仅预览得出的特殊段需要在站位重新确认。未传预览选项时，沿用原有的即时状态和能力检查。

[类型 3 固定点钩锁](navigation-fixed-hooks.md)使用独立的 `fixed_hooks="observed"` 或 `"estimated"`，可与线性钩锁同时启用。v7 有 214 个可规划站位。沿起钩脚底指向配置目标的水平方向前移 38 cm，重新确定落脚面后接入下一段步行。

[Python 接口](../../plans/silver_city/src/services/navigation_planner.py)独立读取本地地图。它不连接客户端，不处理键鼠、步态或任务到达。每个实例维护一条活动路线，内部通过标准输入输出复用本地 Node 进程。请在任务开始前加载，退出时关闭。

## 2026-12-16 本机结果

本次导航包来自 PC 1.0.0.25 清单，构建摘要以 `5ba9c045cfab` 开头。已安装的 1.0.0.26 增量有 23 个 IoStore 索引。其中 15 个缺少匹配资料，可读部分命中的 17 个地图条目和 3 个移动条目均为旧版已有的删除标记。未确认跨版本适用性。实例号、角色真实碰撞尺寸和动态阻挡均未核实。

| 项目 | 本次离线证据 |
| --- | --- |
| 地图输入 | 20,464 个地图文件，含 16,884 个可解析的 `.umap`，另有 5,710 份补充输入。逐文件重试恢复 43 份场景表，移动连接表摘要没有变化。 |
| 地形与碰撞 | 在地图导出对象中只命中 32 个 PCGLandscapeCache，未找到可直接使用的原生导航块或高度场。16,881 个有边界的分区中 5,270 个有碰撞放置记录。FastGeo 仍有 363 个未解析的外部包名和 1,319 个未解出有效碰撞的对象名。 |
| 烘焙 | 5,435,931 个输入三角形，含 2,402 个空气墙三角形。离线灰盒将空气墙单列，碰撞显示数为 5,433,529。6 条坡道检查通过，10 处大平面、1 处空气墙、1 处车辆阻挡体的顶部抽查均未命中导航面。 |
| 覆盖 | 834,775 个细节三角形，313,870 个凸多边形，较仓库历史基准分别少 3 和 1，未确定差异位置。21,807 个局部区域、9,740 条有向跨区出口、615,990 条有向步行边。 |
| 连通性 | 19,018 个纯步行连通分量，含 4,547 个单面孤岛。最大分量有 93,970 个面。各层投影面积累加约 4.52 km²，最大分量约 1.76 km²。上下层重复计面积，没有全地图覆盖率分母。 |
| 特殊连接 | 配置中 470 条，双端吸附成功 292 条，包括快速上升 208、快速下降 28、电梯 4、电车 52。另有 202 条管道样条，双端吸附成功 0 条。全部特殊动作均无本次实机通过证据。 |

新规划器在最大步行分量中完成固定种子抽取的 48 条街区、32 条同 XY 上下层和 16 条长路线。独立孤岛返回 `coverage_unknown`。同 XY 样例脚底为 `[51117.76, 78957.71, 33883.83]` 和 `[51117.76, 78957.71, 34683.83]`，走廊长约 52.52 米。另逐面回放了 402 个多边形，逐步核对剩余走廊。真实地图配置的快速上升只测试了模拟授权和禁用分支。

| Python 本地调用，每例重复 50 次 | 全量热规划 P95 | 全量更新 P95 | 复用几何更新 P95 |
| --- | ---: | ---: | ---: |
| 街区 186.97 米 | 3.96 ms | 3.43 ms | 1.02 ms |
| 换层 52.52 米 | 2.00 ms | 2.11 ms | 0.74 ms |
| 长路线 1,752.73 米 | 14.27 ms | 13.62 ms | 1.79 ms |

Python 加载和建表实测约 4.66 秒。上表按固定起终点重复，含进程通信和 JSON 编解码，不含游戏采样与控制。首次长路线或全量几何传输可能超过 5 ms 预算。Node 层 16 条长路线首次规划的最慢样本为 51.33 ms。移动循环可复用 `compact=True` 并在独立线程准备改道，使用新结果时核对版本。

## 全图翻越候选

打开本地 `plans/silver_city/map-viewer/dist/pc/index.html`，在「翻越候选」中选「花坛」和「越过障碍」，点击「定位附近」。也可以输入 `V005203` 回车，或直接点选粉色连线。黄色端点为 A，青色端点为 B。弧线只标示配对关系，实际轨迹和方向待测。类别按命中的碰撞模型名粗分，模型无明确名称时归入其他碰撞。

本次按 PC 1.0.0.25 的全图已重建导航面，扫描 599,843 段边界，采样 991,462 个位置，检查 474,762 对相向边界。生成 63,553 处几何候选，对应 127,106 个独立方向编号。一个障碍可有多处切入位置。所有端点均已回查到指定面，无实机验证通过项。1,386 处估计净空小于 150 cm，仍作为测量数据保存。

| 模型类别 | 越过障碍 | 上下台面 |
| --- | ---: | ---: |
| 花坛 | 1,080 | 2,973 |
| 花盆 | 904 | 566 |
| 围栏 | 1,358 | 103 |
| 墙体 | 2,264 | 5,619 |
| 其他碰撞 | 14,248 | 34,438 |

### 几何依据和限制

1. 在凸多边形每条边上扣除全部真实共享区间，保留至少 5 cm 的未连接边段。沿边以不超过 120 cm 的间距取样，向外寻找第一条迎面的边界。几何搜索窗取边间距 35–600 cm、高差不超过 250 cm、两侧法线偏离正对方向小于 60°。端点向本面内收约 15 cm，窄角改向本面中心收缩。以上均为采样参数。
2. 在低侧上方 18 cm 水平探测立面，向下探测支撑和凸起顶面，扫描上限为相对低侧 300 cm。剔除已相邻面、明显空隙、空气墙包围盒和受阻切面。沿途向下探针间距不超过 18 cm。估计顶高接近高侧时记为上下台面，保留台顶本身的步行面。其余越过障碍的厚度按低侧水平射线的首末命中估算，可能包含多个物体之间的空隙。
3. 在中心和左右各 20 cm 处查顶部净空，记录上限 400 cm。沿步行面反向及前向探测两端延伸余量，记录上限 500 cm。这些采样没有覆盖全身扫掠、飞行弧线、地形缺口、移动物体或真实刹停能力。薄杆、凹角、斜跨、悬空栏杆及网格以外区域可能漏检。误差或缺测不能推断不可翻越。
4. 仅按原始碰撞构建候选。普通步行连通性、静态出入口表及道具状态保持独立。全图结果为 `navigation-vaults.json`，审核统计和样例见 `vault-check.json`。候选序号限当前 `mesh_revision` 与 `vault_revision`，重新扫描后不能仅凭序号继承授权。

### 向实测端提供数据

```python
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

with NavigationPlanner() as nav:
    link = nav.vault("V005203:ab")
    if link["status"] == "ok":
        print(link["trigger_cm"], link["landing_cm"], link["geometry"])
        print(nav.connections(link["from_surface"])["vault_ids"])
```

示例花坛估高 71 cm，障碍厚度 150 cm，脚底水平跨度 265 cm。`ab` 表示 A 到 B，`ba` 表示 B 到 A。每次查询仅为显式传入 `link_states` 的方向临时建表。除普通特殊连接条件外，该方向还要提供匹配的 `vault_revision` 和 `vault` 能力。不能把一个方向的成功样本自动复制给另一方向。调用方应在验证动作、版本、落脚和通行条件后再传授权。当前数据包未授权任何方向。

已有导航索引后，按下方复现段设置环境变量，保留与网格对应的 `.work/recast` 原始几何，运行以下命令。生成器校验碰撞审核版本，规划器和查看器校验候选摘要。更新网格后应重新扫描。

```powershell
$env:GRAYBOX_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
$scripts = 'plans/silver_city/map-viewer/scripts'
node "$scripts/build-vaults.mjs"
node "$scripts/check-vaults.mjs"
node "$scripts/build.mjs" --pc
.venv/Scripts/python -m pytest -p no:cacheprovider -q tests/test_silver_navigation.py
```

## 用本机样本跑通

从仓库根目录运行下例。样本由下方验证脚本从网格中选择，坐标是游戏世界 XYZ 厘米，Z 向上，人物点取脚底。地图与运行环境的版本由调用方核对，省略地图版本仅适合离线查询。

```python
import json
from pathlib import Path
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

data = Path("plans/silver_city/data/extracted/pc-1.0.0.25/navigation")
cases = json.loads((data / "navigation-examples.json").read_text(encoding="utf-8"))
with NavigationPlanner(data) as nav:
    request = cases["levels"]["request"]
    route = nav.plan(**request, map_id="SP_OW_Main", map_version="1.0.0.25",
                     radius_xy_cm=35, tolerance_z_cm=20)
    if route["status"] == "ok":
        first = route["segments"][0]
        print(route["target"], first["corners_cm"])
        area = nav.region(route["start"]["surface"])
        gates = nav.connections(route["start"]["surface"])
        sample = nav.update(route["route_revision"], request["feet_cm"],
                            grounded=True, compact=True)
        print(sample["status"], sample["route_revision"])
```

| 调用 | 行为 |
| --- | --- |
| `nav.info` | 查看版本、构建摘要、假设的角色尺寸、多边形和区域计数。多边形编号、区域编号和入口编号限本次构建。 |
| `surfaces(feet_cm)` | 列出相同 XY 的各候选面，默认向上、向下各查 1,000 米，按三维距离排列。面边界可对应多个编号。只用于查看楼层。 |
| `coverage(feet_cm)` | 离线排查坐标所在的未解析分区。可选的 `navigation-gaps.json` 缺失或版本不符时返回 `unplaced_cells=None`。结果不决定通行权限。 |
| `locate(feet_cm)` | 按 Detour 细节三角面计算高度。默认水平容差 0.5 cm、垂直 45 cm。可传 `surface` 硬约束和 `previous` 边界偏好。返回原始值、投影点、偏移、所在面与区域。 |
| `region(surface)` | 取当前局部连通区的所有凸多边形顶点和有向步行出口。区域按每边 4 个分块分组，组内再按连接拆分。区域可包含连通的坡道和多层。 |
| `connections(surface)` | 列出本区跨区步行出口和已吸附的特殊连接候选。检查 `source_trigger`、`source_landing` 原始配置与两端吸附偏移。 |
| `plan(feet_cm, goal_cm, ...)` | 新规划替换旧路线，失败时旧路线也失效。支持 `surface`、`goal_surface`、`goal_snap_xy_cm`、`goal_snap_z_cm`、`instance_id`、`visit_id`、`mesh_revision`。目标是脚底点，默认只接受近乎原位的水平投影。门把手、交互点等需先转换为可站立目标。 |
| `update(route_revision, feet_cm, grounded=..., ...)` | 同面或下一步行面保留版本、裁剪走廊并重新拉直。偏离、换层、换目标、门禁变化、显式 `replan=True` 从实际脚底重算。离地时返回 `airborne`，保留原面及待验证动作。恢复接地后独立定位。 |
| `probe(route_revision, feet_cm)` | 检查从最近一次定位直走到候选点能否按顺序穿过已裁剪的共享边，拒绝跨动作或错层。只覆盖静态走廊，不提供动态避障或刹停保证。 |
| `cancel()` | 撤销活动路线并推进版本。旧更新返回 `discard_stale`。版本号仅在同一规划器实例内比较。 |

每个步行段包含有序 `corridor`、`polygons`、`shared_edges`、`corners_cm` 与 `end`。共享边按来源多边形边序给出两个 XYZ 端点，跨分块时按 Detour 链接区间裁剪。端点 Z 来自来源面的边，台阶另一侧可能有高度差。调用 `update(..., compact=True)` 时，只有同一路线版本的更新可省略多边形和边的几何数据。按返回的编号序列复用之前的几何，重新规划始终给全量。普通终点的 `settled`、动作入口的 `trigger`、落点的 `relocalize` 均为待核对条件。实例号缺失时保持空值。

### 特殊通行和改道

- `disabled` 为本次路线的有向禁行编号列表。走廊边使用 `shared_edges[i].id`，道具使用 `link_id`。传空列表恢复。区内封边仅为受影响区域重算临时连接表。
- 只允许原方向。连接必须同时满足 `capabilities` 包含连接的 `kind`，`link_states[link_id]` 中 `verified=True`、`mesh_revision` 匹配、`available=True`、`seconds` 为正值，且 `requires` 内的条件全部具备。验证证据由调用方提供。每次更新须重新提供可用状态。禁止根据静态配置直接给出实测通过结论。
- `ready_in_ms` 是从本次查询开始还要等的毫秒数。预计到达触发点后的剩余时间才计入等待，接近入口时要再核对状态。乘车班次、交互成功与真实落点均需外部观测。管道样条只提供几何候选。
- 首次搜索按面中心连线估算代价，区内查连接表，区间用步行距离下界引导搜索，有可用特殊连接时按累计耗时搜索。热查询复用最近一对步行面的拓扑。最终参考拐点由 Detour 拉直，按 450 cm/s 估算行走时间。结果不保证连续空间中的最短时间。

| 状态 | 解释 |
| --- | --- |
| `outside_coverage`、`surface_ambiguous` | 定位范围内缺少符合要求的面，或非相邻层存在等价候选。检查 `endpoint` 与 `detail`。 |
| `map_version_mismatch`、`map_id_mismatch`、`mesh_revision_mismatch`、`relocalize` | 关卡或版本不符，或活动访问范围变化。旧面引用不能沿用。 |
| `temporarily_blocked`、`conditions_unmet`、`link_unverified` | 放宽限制后才存在完整有向路径。`rejected` 列出一条诊断路径的限制项，不能直接执行。 |
| `coverage_unknown`、`unreachable` | 前者表示资料不足或走廊构造不完整。只有已知覆盖完整的测试地图才允许后者。真实 PC 包保持 `coverage_complete=False`。 |

## 复现和验证

先按[复现指南](../../plans/silver_city/reproduction/README.md)构建 1.0.0.25 的主世界碰撞、Detour 和移动锚点。保留首次构建的 `.work/script-objects.txt`。以下命令只读已有资源，在本地导航目录更新派生索引和测试报告。

```powershell
$env:GRAYBOX_ASSET_ROOT = (Resolve-Path 'plans/silver_city/data/extracted/pc-1.0.0.25').Path
$env:GRAYBOX_NAV_SOURCE = Join-Path $env:GRAYBOX_ASSET_ROOT 'navigation'
$env:GRAYBOX_WORK = Join-Path $env:GRAYBOX_NAV_SOURCE '.work'
.venv/Scripts/python plans/silver_city/reproduction/python/navigation_coverage.py
node plans/silver_city/map-viewer/scripts/check-navigation.mjs
.venv/Scripts/python -m pytest -p no:cacheprovider -q tests/test_silver_navigation.py
```

运行查询所需数据为 `navigation-index.json`、`navigation-anchors.json` 和 `walk-main.detour`。启动时核对版本、网格与锚点的 SHA-256 摘要。`navigation-gaps.json` 按世界分区列出没有解析到放置记录的包与边界。分区盒可以重叠，包含纯灯光、音效等内容，不能用盒数估计地面覆盖率。`navigation-check.json` 记录离线统计，`navigation-examples.json` 保存街区、同 XY 换层、长路线与孤岛样本。合成测试可单独执行 `node --test plans/silver_city/map-viewer/test/silver_navigation.test.mjs`。

`navigation-regions.json` 保存局部区域的全部面编号、连通分量、顶点包围盒、分层投影面积、有向入口和出口、特殊连接编号，以及跨区共享边坐标。区域编号取自该区一个多边形，可直接传给 `region()`。本地离线灰盒位于 `plans/silver_city/map-viewer/dist/pc/index.html`。
