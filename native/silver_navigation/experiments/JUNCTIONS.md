# 三岔口独立转向曲线

这组试验只使用 PC 主城 V9 地面、同版本机动车道中心线和现有行走器的离线模拟。所有新文件在静态导航试验目录下，生产任务未加载这些曲线。道路两侧的步行通道从地面连通性、净空和车道位置推断。未使用游戏输入、实时车辆、画面识别或真实路权标记。

## 固定条件

- 从车道数据选取四个三岔口。中心近似位置以游戏世界厘米表示，依次为 (136400, 36300, 32112)、(129200, 35900, 32112)、(117500, 34900, 32161)、(123400, 58700, 32418)。第三个宽路口和第四个窄路口用作图示。
- 每条道路两边各取一个步行入口。每个路口有六个入口，分成三对道路组合，每对有四种左右侧组合，共十二对连接。排除返回同一条路的掉头。正反两个方向都独立扫掠和回放，四个路口合计 96 次请求。共用一个几何形状不意味着可以反向通过。
- 在名义路口中心约 22 米处，按横向空间和净空寻找实际入口。同时试验能否在入口外侧延长 7.5 至 11.7 米作为支路。无法满足的连接保留为空。先保存入口、公共分支和独立曲线，再从已验证的外侧支路选择额外偏移的试验坐标。实际端点不参与烘焙。每次查询只按 XYZ 定位、匹配入口、检测方向和拼接，不能用序号读取整条答案。
- 同一请求在各方案中使用相同的脚底、目的地、进入方向和初始步态。每段独立起步。行走器本身没有修改。曲线改动后按原有方向和实际地面重建全部高度及有序面序列。
- 这些测试点有意取自可接入的支路，用于比较路口形状。真实全城任意起点的命中率、烘焙时间和碰撞率不能从这里直接得出。

## 试验分层

| 模式 | 每个三岔口的选择 |
|---|---|
| direct | 不走缓存，按普通 P4 规划 |
| one | 每条道路保留一侧入口，走公共分叉。对另一侧的请求回退 |
| hub | 绿线。每条路两侧都有入口，通过共同分叉点，允许附近最多 3.5 米的平滑过渡 |
| three | 每对道路优先替换一条收益最大的连接，最多三对黄线 |
| six | 每对道路最多替换两条，共六对黄线 |
| all | 黄线。尝试全部十二对。每条可单独选形，不能证明改善时保留公共分支 |
| fixed | 入口位置不变。烘焙时就把转弯、净空、绕行和车道条件纳入选择 |
| advance | 在固定方案外，同时尝试把入口和出口沿各自支路向外移 4 米。每对只保留一种几何 |
| flex | 额外尝试只调整入口或只调整出口 |
| crossing | 在 advance 上要求静态车道里程至少三分之二与当地车道夹角达到 60°，不满足时回退 |

**原始几何试验**只做几何准入，普通 P4 取第一个静态候选。公共分叉和独立路径都检查高度、连通、地面扫掠和至少 38 厘米的额外余量。共享段可以在中心附近平滑，黄线可以更早分开或直接连接两个入口。比较采用同一算法的估时、弯道、道路和边界代价。未用行走器回放结果挑选曲线。运行四轮。

**完整规划试验**在上述基础上加入准入和回退。估计最小半径低于跑步速度 450 厘米/秒、转向 100°/秒对应的约 2.58 米时回退。需要额外精确验证、沿机动车道超过 1 米、车道内里程超过全程 35%，或长度超过直线距离的 1.28 倍加 2 米时也回退。所有方案复用相同的 P4 精确模拟规则。每次计时前清空预测缓存，四个工作进程已预热。每段在各方案间轮换顺序。主轮两次，分流距离和过街偏好各三次。

**失败回退**只在最后一组开启。普通 P4 的前五条都未通过精确模拟时，再从最多 48 条几何里按原评分顺序筛选。将候选按水平弧长归一采样 61 点，和每条已试路线相比至少有一处相差 90 厘米，最多再选三条。只接受前向回放到达且通过原生真实轨迹验证的候选。最后再用独立 V9 验证器核查。没有可用解时保留失败，不放宽到达范围。

**复核方式**按输出点、高度、初始姿态、能力和容差完全相同的输入去重，分别恢复全部 50 毫秒时序、检验轨迹与地面，要求实际停点仍在对应走廊内。表格中规划时间包含失败尝试和回退，单列实际总时间和以同轮同请求普通规划耗时替换回退的估算。模拟通行和车道比较取共同成功的段，失败从未计为瞬间到达。速度和车道口径见上级 README。

## 从仓库根目录复现

先按 [构建说明](../README.md) 生成 V9 文件。以下脚本读取本仓库 Python 依赖及地图查看器依赖。各试验使用新目录，单独计时期间避免并行跑其他基准。

```powershell
$base = "native/silver_navigation"
$py = ".venv/Scripts/python.exe"
$bundle = "dist/silver_city/native-planner"
$lab = "$base/build/Release/sc_junction.dll"
$dest = "dist/silver_city/junction-test"
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
$env:MKL_NUM_THREADS = "1"
cmake --build "$base/build" --config Release --target sc_junction
& $py -B "$base/experiments/junction.py" $bundle $lab $dest
& $py -B "$base/experiments/junction_trial.py" $bundle $lab $dest --rounds 4
& $py -B "$base/experiments/check.py" "$dest/static"
& $py -B "$base/experiments/junction_policy.py" $bundle $lab $dest --rounds 2
& $py -B "$base/experiments/check.py" "$dest/policy" --same-session "$dest/static"
& $py -B "$base/experiments/junction_fork.py" $bundle $lab $dest
& $py -B "$base/experiments/junction_policy.py" $bundle $lab $dest --rounds 3 --label depth --modes direct all fixed advance flex
& $py -B "$base/experiments/check.py" "$dest/depth" --same-session "$dest/policy"
& $py -B "$base/experiments/junction_policy.py" $bundle $lab $dest --rounds 3 --label crossing --modes direct advance crossing --diverse
& $py -B "$base/experiments/check.py" "$dest/crossing" --same-session "$dest/depth"
foreach ($name in 'static','policy','depth','crossing') {
    & $py -B "$base/experiments/junction_results.py" "$dest/$name"
}
& $py -B "$base/experiments/junction_plot.py" $dest $bundle $lab 201 0 3 5 fork.png
& $py -B "$base/experiments/junction_plot.py" $dest $bundle $lab west 0 2 4 narrow.png
```

每个子目录下的 sample.json 固定输入，queries.jsonl 保存逐次计时与第一轮几何，replay.audit.json 和 replay.road.json 保留独立验证结果。缺少可用路线时另外输出 unavailable.json。summary.json、comparison.csv 和 by-query.csv 分别提供汇总与明细。

额外的 probe.py 用于诊断六站扰动下最窄的停点与未解决的三岔口。使用与上述脚本相同的三个参数，还需要在试验目录的上一级放置六站 walk-check 结果。它只检查候选，不改写各轮结果。反向搜索给出的几何需要在原方向上重做所有地面校验及三种时序的回放。
