# 白银之城 PC 静态路径规划

此目录提供独立的 C++20 地面规划器、离线烘焙工具和 Python 调用接口。适用于 SP_OW_Main 的 V9 步行网格，输入为脚底与目标的世界 XYZ 厘米，Z 朝上。指定原来的行走能力，胶囊半径 42 厘米、高 192 厘米、上步 45 厘米。

[一级、二级路网与首尾接驳](NETWORK.md) 介绍联合烘焙、查询、独立几何检查和成对基准。下文保留 V9 地面和 R3.1 一级主干的单独构建方法。

正式任务入口、行走器和局部避障保持原样。接口只处理静态步行，显式请求传送、设备或其他特殊能力会失败。现场的车、人、战斗、障碍更新和设备操作不在此库的职责内。

## 构建

需要 Visual Studio 2022 的 x64 C++ 工具、CMake 3.20 或更新版、Node.js、map-viewer 的锁定依赖和带 NumPy 的 Python。构建默认使用仓库 .venv，也可以传 `-Python` 指定解释器。在仓库根目录使用 PowerShell。已有 map-viewer 依赖时跳过安装。使用全新输出目录。

```powershell
npm ci --prefix plans/silver_city/map-viewer
$dir = "dist/silver_city/native-planner"
& native/silver_navigation/build.ps1 -Destination $dir -MotionReview native/silver_navigation/tests/v9-motion-review.txt
& .venv/Scripts/python.exe -B native/silver_navigation/tests/integration.py "$dir/silver_navigation.dll" "$dir/map"
```

CMake 默认取对应 v1.6.0 的 RecastNavigation 源码，固定提交 6dc1667f580357e8a2154c28b7867bea7e8ad3a7。已经有本地副本时给构建脚本加 `-RecastSource` 并传入包含 Detour 的源码根目录。只链接 Detour，许可证随构建产物一起安装。

烘焙适配器读取现有 walk-main.detour 或同名 .gz、navigation-index.json、navigation-anchors.json、地形和车道资料。沿用 V9 的楼层拼缝校验和区域定义。导出的 world.bin 包含私有加载时所需的原始网格和有向边。sc_bake 产生 graph.bin。两个文件使用同一输入版本，必须配套。二进制缓存只供本地受信任的构建使用。bundle.json 提供构建用时及产物摘要。更换地图、交通、地形、胶囊参数或图结构时请重新生成。

## 街道主干烘焙 R3.1

构建脚本用 tools/road_input.py 按路口关系还原机动车道，并核对交通资料摘要。相反方向的车道只有在几何和楼层匹配时才配对。sc_streets 读取 V9 地面和原生区域图，输出 streets.bin。运行时不依赖 Python 的烘焙脚本。

- 沿每侧街道约每 10 米采样一组候选点，用动态规划选出连续步道。局部受阻时扩大搜索范围。如果隔离带挡住了中途换侧的路线，再从上游开始搜索整段窄道和高架步道。与车道的高度差只用于寻找候选，实际连接必须通过原地面的双向高度、台阶和障碍校验。
- 沿街及路口转向禁止在车道带内顺行或逆行。过街处按更密的间隔复核角度。保留路口横穿、分流口短距离过街以及宽路两条车道带之间可通过的区域。车道带由同一高度层的机动车中心线两侧各 2 米估算。它不代表实时车辆位置或道路通行权。
- 按已扣除胶囊半径的导航面计算额外净空。普通步道优先留 56.7 厘米，窄道和转向最低 25 厘米。运行时只有保留原烘焙曲线的部分才能使用窄道余量。新切角和接入段仍按普通通行规则校验。
- 路口合并同层重叠的道路入口，优先连接相邻转向和近似直行的方向，按需补足连通性。重合的转向起段尽量共用，到分岔处再分开。沿街和转向曲线在接点共用切线，两向共用平面几何，分别校验地面高度、台阶和净空。保留原有过街及开阔地连接，未新增建筑群内部路网。
- 两个入口之间优先保持同侧延续。三岔口先找不进入车道的外圈转弯。四向路口按入口的环向次序确定两组对面道路，每组独立连接两侧步道。普通曲线缺失或外圈被迫借道时，沿连接方向划分截面，联合选择横向位置和转向，紧凑路口还可用相切圆弧接入。每条新连接均须通过原有双向几何、楼层、净空和曲率检查。这些搜索仅在烘焙时执行。
- 沿街及路口转向的最小设计半径为 4.5 米，覆盖 7.01 米/秒和每秒 92 度的转向预算。接点同时校验相邻弦的方向变化。运行时对使用主干的整条拼接曲线重新扫掠并检查半径，沿车道距离、过街比例、绕行和净空仍受限制。未通过的候选可能回退到普通地面规划。
- `street-sides.csv` 按路段和侧别记录最终的节点顺序，相邻道路可以共用同一段步道。`street-gaps.csv` 中的 missing 表示该采样点没有候选，实际未接通数见 `street-summary.json` 的 breaks。`street-exposure.csv` 列出沿街步道中过街的有向边。lane_cm 是进入车道带的距离，along_cm 是其中与车道方向夹角在 30 度内的距离，按正反两向统计。汇总中的 parallel_arcs 覆盖全部沿街和转向边。

`-MotionReview` 是可选的离线复核输入。首行为 V9 地面修订号，随后每行是一次轨迹扫掠失败处的 XYZ 厘米坐标。示例文件记录本版初次回放的两个位置。烘焙器只对同层附近的步道尝试局部移位，端点和切线保持不变，重新执行双向校验。更换地图时先省略该参数，修订号不匹配会报错。直接运行烘焙器的用法为 `sc_streets <map目录> [线程数] [复核文件]`。

## 二维主干道预览

在仓库根目录执行。脚本将烘焙结果、导航面和可选的建筑参考层写入同一份 HTML，双击即可离线使用。使用支持 DecompressionStream 的新版 Edge 或 Chrome。无需客户端、行走器或网络服务。

```powershell
$py = ".venv/Scripts/python.exe"
$preview = "native/silver_navigation/preview"
$v9 = "plans/silver_city/data/extracted/pc-1.0.0.28/navigation-walk-v9"
$dir = "dist/silver_city/native-planner"
& $py -B "$preview/build.py" $dir "$dir/streets.html" --edition R3.1
```

本地已有同版 `fastgeo-main` 数据时，可以再加建筑平面轮廓。此步骤依赖 NumPy、OpenCV 和 Pillow。

```powershell
& $py -B "$preview/buildings.py" $v9 "$dir/buildings.png"
& $py -B "$preview/build.py" $dir "$dir/streets.html" --edition R3.1 --buildings "$dir/buildings.png"
```

- 搜索区域、道路编号、`路口 59`、`边 11076`、主场景图钉编号或世界坐标 `X, Y, Z`。点击查询 XYZ、关联路段、净空与转向半径。地面高度由厘米取整的 Detour 多边形顶点插值，仅供预览。不同楼层的投影可能重叠。
- 图层按有向边计数。双向主干共用 XY，叠合显示。主干可达面由地面有向边正向和反向分别遍历后取交集。未接入面可能属于屋顶或需要特殊通行。建筑按 FastGeo 构件名称和高度筛选后作二维投影，仅作方位参考。区域与传送点来自现有 collection-atlas。
- 开启“主干空白”可调节距沿街和转向曲线的平面距离。着色不考虑绕行、高度差或道路宽度。打开“路外接驳”和“广场连接”可核对已有通路。框选待补区域后可导出 JSON，记录地图摘要、范围和可选中心高度。标记不会写入规划器或生成道路。
- 导出时可加 `--edition R3.1 --focus 46 3 33`，依次生成定位按钮。再加 `--reference <旧版构建目录>` 可用紫色虚线叠加旧版对应路口曲线。版本间边号会变，按路口索引和交通来源配对。定位按钮仅影响预览，不参与选线。
- 静态集成测试按最终有向边和实际入口方向检查局部连通。共享分岔点只允许顺着切向通过，不把共用起段的两个出口之间的掉头算作直连。检查范围是相邻两路的外圈转弯和所有四向路口的两侧直行。`street-junctions.csv` 中的尝试次数还包括可选分流和备用组合，不能直接等同于必需连接数。
- 单独检查路口时执行 `& $py -B native/silver_navigation/tests/junction_links.py "$dir/map" --output "$dir/links.json"`。工具从最终索引重建进出关系，并检查同层共用分岔点是否分开后再交叉。输出中每组连接含正反两个方向的边号。缺少必需连接或发现分岔回交均返回非零退出码。

## 换机后继续规划建筑间主干道

仓库已包含 PC 1.0.0.28 的 V9 地面、交通和地形输入。`dist/silver_city/` 下的本地缓存和桌面对比图不随 Git 同步。在新机器按上面的构建命令带上 `-MotionReview` 生成一份 R3.1 基线，保留该目录，用另一输出目录做后续对照。该参数只读取已有的两个 V9 参考位置，不调用行走模拟。

1. 核对 `map/street-summary.json` 的修订号以 `fc6be2b2` 开头，`breaks` 和 `parallel_arcs` 均为 0。R3 的 270 条同侧步道和沿街、路口两类复核结果见 [离线对照](RESULTS.md)。
2. 用 `tools/street_data.py` 的 `StreetData` 读取地图目录。`street-sides.csv` 给出有序沿街节点，`nodes` 中的 `p` 和 `face` 分别是 XYZ 厘米坐标和导航面索引。通过 `line(i)` 读取第 i 条边的完整三维轨迹。节点和边编号只在同一次烘焙内有效。
3. 规划建筑间连接时先看 `src/streets_bake.cpp` 的 `bakeStreets`。其中 `RoadGraph::build` 生成街道主干和路口，`Bundle::plazas`、`visibility`、`gaps` 补充开阔地及接驳边。后者已有可复用的地面连接，但尚未做建筑间连续主干的专项选线。

## 离线调用

```python
from pathlib import Path
import json
from native.silver_navigation import NativePlanner, resolve

base = Path("dist/silver_city/native-planner")
cases = json.loads(Path("native/silver_navigation/tests/cases.json").read_bytes())
request = cases["field"][0]["args"]
with NativePlanner(base / "silver_navigation.dll", base / "map", revision=cases["revision"]) as nav:
    route = resolve(nav, request)
    if route["status"] == "ok":
        walk = route["segments"][0]
        print(route["wall_s"], walk["length_cm"], len(walk["corners_cm"]))
    else:
        print(route["status"], route.get("reason"))
```

- `nav.locate` 按实际地面高度定位，`nav.portal` 返回两个面之间的有向共享边、中心候选和余量。可用已确认的面编号消除歧义。
- `nav.plan` 返回原生校验完成的候选集。候选自带有序面序列、三维几何、逐段真实高度、估计代价。
- 新构建默认读取配套的街道索引并优先横穿。可在 NativePlanner 构造时指定 `street_policy="cross"` 要求该索引存在，也可指定 `"early"` 放宽横穿比例。指定 `"off"` 用于对照。同一进程内用 `with nav.plain_search():` 临时停用。C 接口对应 sc_street_policy 和 sc_street_report。
- `route["street"]["hit"]` 表示最终选用了主干。edge_ids 是配套 streets.bin 的边编号。span_cm 是拼接前的主干长度，retained_cm 为扣除接缝和过街调整后的保守估算。命中表示选中的静态路线使用了主干。
- `resolve(nav, request)` 只调用一次原生规划，取第一条已通过静态扫掠和高度校验的候选，保留走廊、折点、分段高度和统计。`estimated_seconds` 为几何估时。已移除 `evaluate`、`precision` 及模拟标志，原先使用回放回调的调用方请删去这些参数。需要多条候选时直接调用 `nav.plan`。
- 每个请求重新定位和查询。每个上下文一次处理一个请求。候选只在产生它的上下文和本次修订内有效。新请求使旧候选失效。相同环境下串行和并行结果按固定次序合并。
- 对于地面分区不连通、搜索预算不足、楼层歧义和无法验证高度的情况，返回诊断。coverage_unknown 只表示当前地面资料不能证明可达。
- C 接口在 include/silver_nav.h。原生查询仅使用 DLL 和二进制地图，运行时无需 Node。单独执行历史对照和事后回放测试才需要运动库。

## 规划方法

| 阶段 | 实现 |
|---|---|
| P0 | tests/cases.json 固定历史 PC 六站的实际 XYZ、朝向和状态，另保留 14 条历史绕障场景的静态请求。baseline.py 使用正式 FastestPlanner，记录输入源码摘要、所有最终路线和预测轨迹。 |
| P1 | 内存映射私有 V9 数据，构建原生 Detour 查询，逐边验证已过滤的跨层连接。烘焙时用连通分区排除孤岛。不同层同 XY 需要真正的地面连接。 |
| P2 | 在每个有向共享边上按同层真实障碍边求净空脊线和车道偏好。沿边以最多 28 厘米的间距采样距离场，按 0.01 厘米量化。预存面内通行代价、区域内出入口见证路径以及过弯曲线。保留原始边界做精确验证。 |
| P3 | 在区域图和面级图上做有向启发式搜索，主搜索状态使用进入边、16 个方向区间、3 个速度区间。按可用切线长度和侧向空间估算圆弧半径，以每秒 100 度估计时间，加入狭窄、地形和机动车道代价。另比较允许穿越开放区域的投影候选。 |
| P4 | 沿原通道优化共享边上的通过位置。以端部曲率为零的五次 Bézier 连接相邻直线，在局部瓶颈沿墙面法向做平滑移位。XY 改动都重查 Z，先做不超过 20 厘米的地面扫掠，再用不超过 25 厘米的独立采样复核楼层。 |

排序用的速度和角速度只影响选路。输出没有逐段速度命令。几何估时以 70 厘米附近的等距采样计算转向和连续制动代价。有限预算的多候选搜索不保证全局最优。

起终点贴边、窄路、急弯和短途都按静态代价选线。运行时不创建行走器、模拟池或局部路径窗口。普通地面搜索和真实高度采样保留，单独的 `nav.validate` 可供测试工具检查给定轨迹。静态验证不保证行走器在不同控制间隔下的实际停点。

## 行人路线与过街

没有人行道路权标签的地方以可走地面、同层车道中心线和有效净空推断路外通道。在地面网格中保留横穿道路的可能。机动车道内沿道路方向的距离和预计降速的代价更高，反向行走同样计入。平行电车轨道与活动车辆没有混入静态机动车道数据。

规划器按车道的局部切线把相邻同方向车道组合成过街段。进入和离开前后通过多项式调整，让曲线在路外转向，尽量短直地横穿。修改后重新检查地面、净空、时间和转角。行进中的净空和起终点净空分别计价，避免贴墙终点掩盖途中瓶颈。这里没有移动终点或增加速度指令。

独立计时以 50 毫秒一步恢复模拟脚底位置，包含停住不动的采样帧。每次恢复都与原模拟轨迹逐点核对。按实际位移分为高速（至少 6.5 米/秒）、低速移动（0.02 至 2 米/秒）和静止（低于 0.02 米/秒），中间速度另外保留。车道最近线段需与脚底高度相差不超过 1 米。进入距中心线 2 米的范围后，与切线夹角合并正反方向，30 度以内为沿车道，60 度及以上为横穿，中间为斜穿。交叉路口只计最近的合格线段。没有把车道带当成车辆真实碰撞范围。

全图主干和早期 P0 至 P4 的四轮交替计时与路线质量见 [六站结果](RESULTS.md)。步行主干和路口分流的小样本研究见 [experiments](experiments/README.md)。全图主干现已接入本目录的规划器。

## 单独运行的离线测试

以下是独立测试工具，常规烘焙和预览均不需要执行。首次从干净检出执行行走模拟，需要仓库的 Python 运行依赖、并行预测依赖及本地运动库。Windows 上可按以下步骤准备。如果已有 `native/flat_motion/build/flat_motion.dll` 和相应依赖，可跳过。只构建导航索引和运行静态集成测试无需此步骤。

```powershell
$py = ".venv/Scripts/python.exe"
& $py -m pip install -r requirements/runtime.txt -r requirements/optional-navigation.txt ziglang==0.14.1
& $py -m plans.silver_city.motion.build
```

全图主干与普通 C++ 的同条件六站对照使用以下命令。传入可选的 `--reference` 并指定上版 native1.json，可逐点核对普通规划是否复现。每轮交换计时顺序。默认仅保存静态查询，明确需要行走验收时可以另加 `--replay`。

```powershell
$dir = "dist/silver_city/native-planner"
& .venv/Scripts/python.exe -B native/silver_navigation/tests/street_compare.py $dir "dist/silver_city/city-benchmark" --rounds 4
```

从仓库根目录执行。结果目录应当不存在。全程离线，不连客户端。图表用 Matplotlib 和 Windows 微软雅黑字体。

```powershell
$py = ".venv/Scripts/python.exe"
$dir = "dist/silver_city/native-planner"
$results = "dist/silver_city/native-planner-benchmark"
& $py -B native/silver_navigation/tests/benchmark.py $dir $results --rounds 4
& $py -B native/silver_navigation/tests/results.py $results
& $py -B native/silver_navigation/tests/plots.py $results
```

每轮都启动新的规划会话，先执行同一条不计时的转场请求。C++ 首算包含请求、搜索、几何和高度校验、静态排序与结果返回。单独记录会话加载。第一轮额外回放 14 条样本。所有最终选中路线都再由独立模拟器和原有 JS 地面验证器检查，事后验收结果不会反馈给本次选线。扰动测试冻结路线，使用两种起始偏航偏差和 40 至 60 毫秒的采样间隔。

指标定义见 tests/results.py。最小余量从已按胶囊收缩过的网格边界计算，时序余量再扣除相邻仿真位置之间三分之一路程。车道里程按照同高度层车道中心线两侧 2 米统计。全程没有加入真实动态交通。
