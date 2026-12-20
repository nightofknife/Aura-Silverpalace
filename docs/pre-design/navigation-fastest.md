# PC 按实际通行时间选路

[FastestPlanner](../../plans/silver_city/src/services/navigation_planner.py) 接收脚底和目标的世界 XYZ 厘米坐标，使用 PC 的 XYZ 跟线神经网络和动作模拟器，为可执行的候选路线估算到达时间。路线形状、经过的通道和装置组合都参与选择。走大路、居中、最短距离和固定装置顺序都没有优先权。

这是有限候选搜索。选中结果代表当前搜索和模型所预测的最快可行走法，无法保证全图数学最优。预测与实测分开，实际使用装置仍由执行器核对身份、可用性、方向和落点。

## 直接调用

实机 `session.navigate` 在出发前比较[当前脚底和已解锁思维图钉](navigation-fast-travel.md)。下方 `nav.plan` 始终从明确传入的位置离线规划，不读角色解锁状态。

从仓库根目录使用项目 Python 环境。需要本机重建的 PC 1.0.0.28 `navigation-obstacles-v7`、map-viewer 的 Node 依赖和 [PC 动作模拟器](../research/pc-motion28.md) 的数值表与 FlatMotion。建议在同一会话中保留一个常驻规划器。下面的调用仅作离线规划。

```python
from plans.silver_city.src.services.navigation_planner import FastestPlanner

with FastestPlanner() as nav:
    result = nav.plan(
        [142980.566721, 34706.781820, 32126.274808],
        [142625.0, 18755.0, 31870.0],
        camera_yaw=36.442, camera_pitch=-1.918,
    )
    if result["status"] == "ok":
        print(result["estimated_seconds"], result["motion"]["actor"])
        print([(s["kind"], s.get("setup_id")) for s in result["segments"]])
    else:
        print(result["status"], result.get("reason"))
```

- 默认使用仓库内的 `route_xyz_v2.npz` 和 Munin。指定已有动作权重时传 `FastestPlanner(actor=RouteActor(path))`。规划与执行要使用同一份权重，模拟具有独立的循环网络记忆。已加载的规划器不要跨角色或换模型复用。
- 输入已知的 `camera_yaw`、`camera_pitch`、`character_yaw`。静止起步时默认跑步档，没有提供朝向则按该段起终点方向估计。移动中可传 `velocity_xy_cm_s` 和 `gait`（Walk、Run 或 Sprint）。当前版本无法从这几个数复原上一段的完整动画脚相。
- 独立调用 `FastestPlanner.plan`，省略能力和装置选项时，会比较步行与该地图上已有 PC 观测的升跃、快速下降、类型 3 固定钩和端点滑索。传 `capabilities=[]` 只走地面。可以显式传入各装置的 `observed` 或 `estimated` 模式。估算连接保持 `planning_only`。传入实际能力、冷却或有向连接状态时沿用原导航的显式约定。
- `allowed_links`、`max_transfers` 可限定业务允许的动作，`disabled` 禁用已知封闭边。普通寻路无需给路点或装置顺序。只有专门验证指定装置时才传 `via_device` 或 `via_devices`。默认自动调整试跑数量，显式 `motion_candidates=1..32` 时固定每段首轮上限且不做第二轮修正，供离线预算对照。
- `motion.trials` 保留候选长度、预测用时、峰值偏差、碰撞淘汰位置及贴边余量。候选长度采用水平距离，正式 `segments[].length_cm` 沿 XYZ 折线。总用时已包含装置剩余冷却、动作耗时和地面模拟，勿重复加上滑行或冷却。规划本身的等待应另计。路径裁剪后的 `motion.partial` 仅按剩余长度换算时间。
- `NavigationPlanner` 原有默认值及 `short`、`stable` 保留。已有实例可以在 `plan` 显式传 `route_style="fastest"` 并提供同样的装置选项。在 [PC 装置移动](navigation-device-travel.md) 中直接把 `FastestPlanner` 实例交给 `session.navigate`。执行时仍由任务传入 `devices`、`mode`、`max_transfers` 和可选的 `link_ids`，钩锁需要匹配地图的 `hook_map`。规划端不会主动连接游戏或发送输入。

## 规划耗时和实机结果

同一张网格可以复用起终点、入段偏航、候选预算、禁止边和候选走廊都相同的地面几何。每次请求仍重新判断动作许可、冷却和当前轨迹。用 `motion.geometry_cached` 查看复用的地面段数，`motion.cached` 表示复用的模拟结果数。

带有明确 `RouteActor` 的 `FastestPlanner` 可并行试跑长距离候选。安装[可选依赖](../../requirements/optional-navigation.txt)后，默认根据 CPU 数量选择最多 4 个子进程。显式传 `rollout_workers=0` 可使用串行模式。没有可选依赖时仍能串行规划。各子进程独立模拟，主进程按原候选顺序核对碰撞、排序和发布路线。使用 `with` 或调用 `close()` 释放资源。

2026-12-20，PC 五装置复测的首算从 2.42 秒降至 1.57 秒。同一路线从启动到第五次落地用时 69.86 秒。最终停车超出水平容差 3.34 厘米。[持续轴实测](../research/pc-forward-axis.md)分别记录了首算、落地、首次经过和停车时间。

## 路线如何产生

1. [搜索不同走法](../../plans/silver_city/map-viewer/scripts/navigation-time-search.mjs)。分区搜索提供连通性基准。另一组搜索穿过实际共享边，计入当前朝向、可并行的转向与前进、装置时间和剩余冷却。允许捷径时，反向计算忽略墙体的装置下界。额外尝试绕过连续窄口，以及低估一次装置时间来寻找可能漏掉的捷径。最终比较恢复真实的动作时长。
2. [生成连续线](../../plans/silver_city/map-viewer/scripts/navigation-time-lines.mjs)。在每个候选通道里同时尝试直连、缩短折线、将转向摊到弯前弯后、平滑和原稳定线。每条弦都必须按顺序穿过共边，按所在层采样地面高度。先验角度和长度只帮助缩减候选，移动控制器不会被强制依次到达中间顶点。
3. [预测控制器表现](../../plans/silver_city/src/services/navigation_time.py)。在 20 Hz 下运行原 RouteFollower 和 RouteActor，驱动 60 Hz 的 PC CommandEnv。模型输出步态和双轴镜头，离线模拟仍采用已有步态动力学，实机执行由持续前进轴负责。终点计到完整停稳，接近装置计至对应触发区或计划站位，钩锁另估相机获取时间。平移速度来自原动作模型，坡道通过实际高度序列进入网络。没有额外拟合坡面摩擦、动态交通或战斗。
4. [检验轨迹并选路](../../plans/silver_city/map-viewer/scripts/navigation-time.mjs)。逐步检查实际预测轨迹的墙体、楼层和方向，覆盖松键滑行，长路线在发现碰撞后提前停止试跑。每 5 厘米内插检查轨迹余量。在其他可行候选存在时，优先选择能容纳当地速度下一个 60 Hz 物理帧误差的走法。只比较成功的到达预测。对失败线路尝试换通道、合并同一可走面内的前后段，或按追踪误差反向移动局部折点。重新从起点模拟，不能拼接两个不连续的角色状态。
5. [执行和落地](../../plans/silver_city/src/services/device_travel.py)。候选不写入活跃路线。只有选中的通道会发布到当前版本。每次预规划检查目标、能力、已使用的方向、预测楼层和朝向。已评分且条件一致的后续路线可直接复用。真实落地仍要复核版本、站位和第一段共边。目标变化、进入另一层或许可变化时按当前状态重算。

`coverage_unknown` 配合 `no_ground_profile` 或 `no_feasible_prediction` 分别说明地面高度或轨迹检查没有通过。它不证明目的地不可达。模型或动作数据缺失会返回 `model_unavailable`，不把旧匀速估时标成网络预测。

## 离线验证结果

2026-12-19 UTC。两种方案在同一套权重、同一起始状态、同一地图与同一任务条件下对照。表中用固定 20 Hz 的结果。节省比例只统计双方都完成的路线，规划耗时计入后以常驻工作进程为基准。

| 对照 | 原规划完成 | 新规划完成 | 共同成功中提速 | 移动时间节省 | 计入规划与准备后节省 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 首轮独立验收，实机同款权重 | 27/30 | 29/30 | 25/27 | 10.59% | 8.24% |
| 最终回归，实机同款权重 | 33/39 | 39/39 | 29/33 | 9.25% | 6.67% |
| 最终回归，仓库默认权重 | 33/39 | 39/39 | 30/33 | 12.23% | 9.75% |

第一轮唯一未走通的窄路有两个连续直角弯。修改后会沿已修正的线继续处理下一个接触点，额外 12 次变时序回放全部成功。39 项回归复用了这条路，不能当成第二批独立样本。实机同款权重的两组变时序回归和默认权重的一组变时序回归也都完成了 39 项。动态障碍、F 提示和完整起降过程仍需实机验证。

实机同款权重为 `xyz-76eb9a6a46d5`，默认权重为 `xyz-4cb0684f7b77`。在前者的最终回归上，新规划耗时中位数约 1.00 秒，原规划约 0.13 秒。首次加载地图另需约 7 秒。个别路线没有加速，尤其是可走通道很窄时。实机同款权重在 `eval-11000-6` 上选择了与原路线同为 33 秒的走法，预测 28.85 秒的候选有一处高速贴边，仅剩约 5 厘米余量。

同一组起终点开放装置自由选路时，实机同款权重选择 224.20 米纯地面路线，预计 36.55 秒。要求按顺序通过固定钩、滑索、两次升跃和一次下降时，地面线长由 293.44 米降到 279.52 米，模拟时间由 81.69 秒降到 74.71 秒。后者计入首段准备仍节省约 5.70 秒。两种任务单独计时。

## 对照与复现

本机回放详见 [验证数据](../research/pc-fastest-planner.json)。[固定请求](../../tests/fixtures/silver_time_routes.json) 的前 30 条来自当前 v7 网格，按起终点水平直线距离分三组，各取 10 条。它们按静态连通性采样，未用移动模型估分挑样。后 9 条为六个装置场景和三个开发中遇到的难例。

以下命令在仓库根目录运行，仅访问本地文件。默认用仓库权重。如需复核前一轮实机同款模型，需在本机保留对应的 `selected.npz`。

```powershell
.venv/Scripts/python.exe -m tools.evaluate_silver_planner --cases tests/fixtures/silver_time_routes.json --seed 32287 --stress 1 --output dist/silver_city/pc-planner-bundled.json
.venv/Scripts/python.exe -m tools.evaluate_silver_planner --cases tests/fixtures/silver_time_routes.json --weights dist/silver_city/pc-stability-20261217/selected.npz --seed 32287 --stress 2 --output dist/silver_city/pc-planner-field-weights.json
```

每个请求只选线一次。时钟 0 用固定 50 毫秒，之后各轮把同一条线在 42、50、58 毫秒的采样间隔下重放。两种规划器在同一轮使用相同的间隔序列。每一轮分别统计双方完成、单方完成、停偏和碰撞。仅对双方都完成的样本求总用时的降幅。报告中的 `including_ready_s` 为节省秒数，包含常驻进程内的规划和首段高程准备。首次加载整张地图的耗时单列。这里没有把滑索、钩锁或升降装置的游戏可用性当成已验证，装置时间来自记录或地图估计。

涉及预规划的验证还用原实录的五个落地坐标检查版本推进、续走走廊及预取令牌。这个测试只回放静态坐标，无法确认新路线是否会在游戏里触发同样的操作。

## 实现位置

- [Python 接口与工作进程](../../plans/silver_city/src/services/navigation_planner.py)
- [PC 控制器计时](../../plans/silver_city/src/services/navigation_time.py)
- [通道和装置搜索](../../plans/silver_city/map-viewer/scripts/navigation-time-search.mjs)
- [折线、弯道与轨迹修正](../../plans/silver_city/map-viewer/scripts/navigation-time-lines.mjs)
- [候选试跑、碰撞检查与计时排序](../../plans/silver_city/map-viewer/scripts/navigation-time.mjs)
- [新旧方案对照入口](../../tools/evaluate_silver_planner.py)
