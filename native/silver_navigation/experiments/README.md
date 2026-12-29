# 步行主干复用小样本试验

这是离线试验，单独构建，未加入常规 DLL 选路。对照为同一 C++ 库全程重新规划地面路径。第一部分比较直路接入口间距，只计 C++ 原生耗时。第二部分比较同一路口不同进出方向的完整连接，另有把条件模拟和普通规划回退计入的对照。详见 [三岔口试验](JUNCTIONS.md)。

## 样本

取布客区一条约 328 米的既有方向作为参考，使用朝向沿 Y 轴的独立请求生成三维主干。先完成该步骤再放测试点。A、B 两组分别在主干两侧按固定纵向站位与横向目标距离放置 13 个点。选点只看静态地面、同层净空和车道位置。两组无相同端点，每组用不同顺序连接 12 段，含双向、短途和远距离。主干的原始起终点不参与序列查询。sample.json 保存主干折线、站位、顺序和入口数。

参考线的几何及有向面序列在计时前生成并常驻内存，模拟需要持久化的静态缓存。实验没有建立全城多主干网络，不能据此推出全图总体提速。主干选择也不使用测试对的原有查询结果。每个请求都重新计算两端与主干的关系，检查 Z 高度、碰撞和最小余量。

## 算法对照

| 名称 | 做法 |
|---|---|
| direct | 常规原生搜索和几何优化，返回第一条静态候选 |
| topology10 | 只复用中间经过的面，对整条路线重新生成几何 |
| curve 数字 | 数字表示以米为单位的入口间距。尝试与主干切线连续的接入，直接复用主干中段 |
| access 数字 | 直接接不上时，先在两端搜索支路，再平滑两处接缝并复核全线 |
| coverage 数字 | 入口间隔 20 米，限制在主干中部对应百分比的长度内 |
| phase 数字 | 整条街的入口向前平移半个间距，测试对网格相位的敏感度 |
| min 数字 | 最近入口组合的可复用长度低于给定米数时，使用普通规划 |
| catchment20 | 预计算每个入口附近的可达面和近似接入代价，筛去支路绕行过远的尝试 |
| visible20 | 用静态地面网格判断两端是否有无遮挡的连接，先排除明显跨墙、跨楼层的候选 |

普通曲线最多尝试 6 个入口组合，额外的支路搜索最多尝试 2 对。所有组合都拒绝明显绕远、过窄、转弯过急、车道暴露过多或高度复核失败的线形。没接上的请求现场重新运行普通规划，所有尝试及回退用时计入。入口更密时，在固定搜索预算内，同一路口的相似入口可能挤掉远一点的好入口。因此提高均匀密度不保证提高成功率。

每轮交错执行方案，次序轮换。汇总中的原始用时是各轮 12 段合计的算术平均。额外列出按相同请求校正的回退估计，保留失败尝试实耗，只将回退时重复运行的普通搜索替换成同轮对应普通查询的实测时间。原始结果与校正口径分列。烘焙墙钟单独记录。

模拟验证对完全相同的三维点列、高度、姿态与容差去重，再逐条调用原版地图的独立验证器。试验没有拿模拟结果反过来挑选静态路线。即使模拟器报告到达，若停点所在面不在对应走廊内，仍记为失败。测得需要精确复核的请求可见 by-query.csv，正式接入前必须像核心库那样执行按需精确复核。

## 复现

在仓库根目录执行。先按上级 README 构建正式库，并保持构建目录一致。目录名称可以更换。使用与六站相同的 Python 环境。

```powershell
$base = "native/silver_navigation"
$py = ".venv/Scripts/python.exe"
$map = "dist/silver_city/native-planner/map"
$exe = "$base/build/Release/sc_arterial.exe"
$lab = "dist/silver_city/street-study"
cmake --build "$base/build" --config Release --target sc_arterial
& $exe $map "$lab/A" 3
& $exe $map "$lab/B" 3 holdout
& $exe $map "$lab/C" 3 main filter
& $exe $map "$lab/D" 3 holdout filter
foreach ($name in 'A','B','C','D') {
    & $py "$base/experiments/check.py" "$lab/$name"
    & $py "$base/experiments/results.py" "$lab/$name"
}
& $py "$base/experiments/plot.py" "$lab/A" "$lab/B" "$lab/arterial.png"
```

对过滤试验可给 check.py 指定 `--same-session` 并传入同次测试对应的已验收目录。仅在地图、模拟器与配置相同的情况下使用。底层仍按完整输入逐项相等复用轨迹，对不同输入重新模拟，所有输出重新独立扫掠。

另取约 214 米的第二条街，在两个街段上各放两组独立测试点，保持每组 12 段。每个方案交错运行四轮，汇总按实际用时加权。可沿用上面的变量，输出目录另外选择。

```powershell
$d = "$lab/density"
foreach ($job in @('C main street4','A main street3','D holdout street4','B holdout street3')) {
    $name, $set, $street = $job.Split(' ')
    & $exe $map "$d/$name" 4 $set density $street
}
foreach ($name in 'A','B','C','D') {
    & $py "$base/experiments/check.py" "$d/$name"
    & $py "$base/experiments/results.py" "$d/$name"
}
& $py "$base/experiments/density.py" $d
```
