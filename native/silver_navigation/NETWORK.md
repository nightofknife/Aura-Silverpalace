# 全城步行路网与首尾接驳

这个模块供 Windows PC 端静态寻路使用。输入是角色脚底和目标的世界 XYZ 厘米，Z 向上。运行时使用 V9 地面、R3.1 街道和同版二级主干。返回连续曲线的采样点、每段地面高度和按通行顺序排列的多边形引用。没有速度指令或额外停点。

首次构建请先看[仓库随附的数据与复现命令](fixtures/README.md)。已有 R3.1 包时可直接使用下文流程。[离线对照结果](NETWORK-RESULTS.md) 记录测试范围、耗时和路线质量。

## 从现有地图生成新包

在仓库根目录运行以下命令。旧包及二级数据保持只读。请为 `-Destination` 选用独立目录。二级图的生成方法见 [全城二级主干](experiments/blocks/README.md)。

```powershell
$n = 'native/silver_navigation'
$base = 'dist/silver_city/pc-nav-junctions-1230/release'
$layer = 'dist/silver_city/pc-nav-city-l2-1231/secondary.json'
$root = 'dist/silver_city/pc-nav-network-example'
$out = "$root/bundle"
$b = '.pytest_tmp/network-build'
$py = '.venv/Scripts/python.exe'
& "$n/build.ps1" -Destination $out -BuildDirectory $b -StreetBundle $base -SecondaryLayer $layer
```

可用 `-RecastSource` 指定已有的 RecastNavigation 源码目录，避免构建时下载依赖。需要 VS 2022 的 x64 C++、CMake、Python 和 NumPy。沿用一级图时无需重导出原始地面。全量重新导出时省略 `-StreetBundle`，并保证二级层绑定重新生成的街道摘要。若地图或街道变化，先重新烘焙二级层。只提供 R3.1 包时仍能单独运行原有算法，用于对照。

[输入工具](tools/network_input.py) 检查 `secondary.json`、同目录的 `connections.json`、地图版本和一级图摘要。C++ 编译器 `sc_network.exe` 输出 `map/network.bin`。外层 `bundle.json` 记录构建耗时及哈希。运行目录要保留同包的 DLL、调用端和 map 文件夹。二进制文件限本地受信任输入，不能混用不同网格、车道或碰撞参数。

## 一次调用

```python
from pathlib import Path
import sys
root = Path("dist/silver_city/pc-nav-network-example/bundle").resolve()
sys.path.insert(0, str(root))
from bindings import NativePlanner
from routing import resolve

with NativePlanner(root / "silver_navigation.dll", root / "map", street_policy="cross") as nav:
    answer = resolve(nav, dict(
        feet_cm=[136590.818366, 29076.918038, 32148.848392],
        goal_cm=[135553.6376953125, 33824.22180175781, 32131.0546875],
    ))
    if answer["status"] == "ok":
        print(answer["street"]["network"])
        print(answer["segments"][0]["length_cm"])
    else:
        print(answer["status"], answer["reason"])
```

同一上下文可连续处理请求。调用一次 `resolve` 对应一次 `sc_plan`。直接调用 `nav.plan` 可请求多个备选。每个并发调用方使用独立上下文。在原生接口中复制需要保留的数组，下一次规划会更新其内容。所有计算均为离线几何查询，不会启动游戏或运行移动模拟。

## P0 到 P5

| 阶段 | 计算与保证 |
|---|---|
| P0 联合路网 | 按记录的父边和弧长切分街道与支路，保留两种密度、原始曲线及方向。相同 XY 不会自动建边。分别验证正反两向和可接续的转弯。|
| P1 首尾索引 | 从可通往主干的接入点，在有向导航面上分别反向和正向扩展。每面每方向最多保留五个空间有区别的候选。每条记录可以按父索引还原真实共享边。记录有向边能否到达主干或从主干到达，避免在盲端强行掉头。|
| P2 连续接驳 | 比较可见入口与绕墙入口。在原曲线内沿弧长选择合流位置，匹配切线。若常规圆弧全部失败，缩短弧线裁切量，在当前端重新搜索受限地面走廊。新曲线仍须通过有向地面、台阶、墙体和净空验证。|
| P3 联合搜索 | 一次带多个起点和终点的 A* 搜索，有向路段作为状态。每条边保留低成本到达和更适合横穿的到达方式。16 个参考点按最远点迭代选取，忽略转向限制，双向取较小权重并向下取整。所有出口及其接驳成本一同参与剩余成本下界。|
| P4 拼接 | 已烘焙的中段直接复制 XYZ、每段高度数组、走廊和车道区间。只验证新接驳及两处接缝的滚动高度和碰撞历史。整线仅做几何计价，无整条主干重新扫掠。|
| P5 复核 | 开发数据与计时样本分开。独立静态工具从基础地面重算输出几何，核对引用、方向、Z 和缓存片段。该检查不进入生产查询或计时。|

### 选择原则

- 没有挡路且净空充分的短线可直接返回。起终点共用一段接入走廊时，可以在共用面相接。短途和广场允许生成新的区内路径，与主干方案按整线成本比较。
- 烘焙时补充局部联络段。先检查可见且能连续转向的路段，再沿地面共享边寻找遮挡后的通路，最后对存在明显绕行的地段加密检查。新增连接都须双向验证。单个路口某个方向失败时只剔除该方向组合。
- 成本综合静态时间估计、累计转角、弯曲半径、宽度、车道占用和沿车道行走风险。参考速率 701、450、150 厘米每秒和转速 100 度每秒用于计价。几何评分不等于实机耗时。
- 若两端缺少可用接驳或主干上无合格组合，允许走原有向地面搜索。不同地面连通分量、无充分楼层证据或无法生成连续高度时保留原失败原因。未标注的导航面不外推为保证可达。

### 查询统计

`street.network` 和 `sc_network_report` 描述这次查询的第一条结果。其余备选各自的边序列、保留长度用 `sc_street_report` 按索引取。加载联合图后边号来自 `network.bin`，不等于 `streets.bin` 编号。用 [network_data.py](tools/network_data.py) 读取类型、原始边/支路来源、地块和合法后继。

| 字段 | 含义 |
|---|---|
| `mode` | 0 基础或未查询，1 直达，2 复用路网，3 区内新曲线，4 基础地面回退。最终可用性以顶层状态为准。|
| `head_labels / tail_labels` | 两端读取到的预计算候选数。直达时可跳过读取。|
| `head_options / tail_options` | 经过几何验证后可用于路网搜索的两端接驳数。|
| `searches / expanded` | 联合主干搜索次数和展开量。局部地面备选另计。|
| `lead_cm / tail_cm` | 选中主干方案两端新生成的长度，包括并入、离开处裁切的部分。|
| `cached_cm` | 一级、二级和预烘焙联络段的复用长度之和。区内新曲线、直达和全图回退均不计入。|
| `label_ms / connector_ms / graph_ms / assemble_ms` | 候选检索、接驳、路网搜索和拼接的分项耗时。总耗时还包含定位、区内比较和结果交付，分项不宜直接相加代替端到端计时。|

## 复现实验

使用原始 R3.1 包和新包，`requests.json` 固定输入和分组。随机样本来自楼群周围的 V9 地面采样，两端距建筑投影不超过约 15 米，距离原一级主干的网格路径至少 10 米，额外净空至少 55 厘米。样本位于建筑群内可走空间，不代表可进入任意建筑室内。按两端的 XY 直线距离分组。每组先独立抽 6 组用于开发，再按指定数量抽取评估请求。开发样本、历史路线和待补区域不参与主要随机集统计。

```powershell
$work = '.pytest_tmp/nav-city-l2-1231'
$picture = 'dist/silver_city/pc-nav-r3-static-1230/buildings.png'
& $py "$n/tests/network_samples.py" $work $layer $picture "$root/requests.json" --seed 20261231 --n 24
& $py "$n/tests/integration.py" "$out/silver_navigation.dll" "$out/map"
& $py "$n/tests/network_checks.py" $out "$root/requests.json"
& $py "$n/tests/network_compare.py" $base $out "$root/requests.json" "$root/paired" --rounds 4
& $py "$n/tests/network_results.py" "$root/requests.json" "$root/paired" $root
cmake --build $b --config Release --target sc_junction
& $py "$n/tests/network_audit.py" "$out/map" "$base/map" "$b/Release/sc_junction.dll" "$root/requests.json" "$root/audit.json" "$root/paired/before-0.json" "$root/paired/after-0.json"
& $py "$n/preview/network_report.py" $root $picture "$root/白银之城-路线对比.html"
```

重新抽样需二级图工作目录中的分区网格、聚落掩码，以及 SciPy、Pillow 和 NumPy。已有冻结的请求文件时可以跳过抽样。统计用两版分别加载的原生 DLL，使用同一套 Python 计时调用。每轮按相同顺序逐个发请求，轮换两版先后，每次只取一个结果。加载和预热均单列。先求每条路线跨轮次的中位数，再按分组计算平均值、中位数和 P95。质量只比较两版都成功的请求，失败记录和耗时均保留。检查器会拒绝跨轮次变化的输入、结果或有向边序列。

`routes.csv` 包含两端脚底坐标、逐条耗时、分项与净空等指标。二维对比页可离线打开。橙色虚线表示 R3.1，绿色实线表示联合图版本。勾选“拆分路线”可分别查看接驳、一级、二级和联络段。地面为俯视投影，层级以实际 XYZ 和走廊为准。
