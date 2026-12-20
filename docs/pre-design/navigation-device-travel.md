# PC 设备导航与自动互动

普通 `session.navigate` 现在会先比较[已解锁思维图钉和直接走的总耗时](navigation-fast-travel.md)。只复测地面路线时传 `fast_travel=False`。单装置试验和指定必经顺序的路线保持原起点。

2026-12-20 起，地面跟线使用[持续前进轴](../research/pc-forward-axis.md)。下文历史实测中的 W 和 Shift 表示采集当时的控制方式。装置仍逐次核对目标、按 F、确认落地。

需要让移动模型参与选路时，使用 [FastestPlanner](navigation-fastest.md) 代替下文示例里的 `NavigationPlanner`。装置执行器会自动传入起始镜头、动作范围和剩余交接次数。原规划器按接近距离筛选测试装置，新规划器会比较包含装置动作和落地后步行的总时间。

2026-12-19。使用已运行的白银之城 PC 桥接，限制在可见、未最小化的后台大世界。地面移动沿用现有 XYZ 路线网络。接近设备时同步检测互动，目标匹配就复核并按一次 F。无需拖动系统鼠标或按住 Alt。按 Esc、游戏进入前台或绑定变化会中止输入。

## 直接测一个装置

以下代码使用已有的 `SilverCitySession`，每个任务独占一个 [NavigationPlanner](../../plans/silver_city/src/services/navigation_planner.py)。地图查询本身只读。`session.navigate_device` 会实际移动并使用装置。各示例是独立任务。

```python
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

pc = "plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7"
with NavigationPlanner(pc) as nav:
    result = session.navigate_device(nav, "SMRapidAscent", max_walk_cm=25000)
```

默认 `mode="observed"` 只考虑当前网格有实机记录的方向。省略配置号时按接近路线的实际步行长度选择。只接受能在步行预算内到达的站位，不用直线距离代替真实行程。没有指定 `goal_cm` 时完成一次交接并在出口停稳。指定编号、上层目的地和 `mode="estimated"` 时也可挑选尚未实测的装置。两种模式都必须从当前可用的游戏互动对象取得最后确认。

```python
with NavigationPlanner(pc) as nav:
    result = session.navigate_device(
        nav, "SMRapidAscent", setup_id=30145, mode="estimated",
        goal_cm=[135696.240234375, 20651.37481689453, 33243.82629394531],
    )
```

只预览可以用 `nav.plan_device(feet_cm, "SMRapidAscent", setup_id=30145)`。底层 `via_device` 限定一个有向连接，两端分别规划纯步行段。指定的路径不能被另一台装置或纯步行替代。使用 `nav.rapid_ascents()` 查看全部入口，或传入配置号查看一个装置。测试钩锁时把类型换成 `SMHook` 或 `SMFP`，并传入由[互动索引](../research/pc-interaction-read.md#固定点钩锁的候选落点)加载的 `hook_map=HookMap(path)`。固定点只支持类型 3。线性钩锁可指定 `direction="A_to_B"` 或 `"B_to_A"`，仅从两端挂入。

## 快速下降

使用 `nav.rapid_descents()` 查看可用入口和被排除的连接。用 `nav.plan_device(feet_cm, "SMRapidDescent", setup_id=30138)` 只预览接近路线、下降和出口。以下调用会从实际位置接近 30138，在下层恢复控制后结束。

```python
with NavigationPlanner(pc) as nav:
    result = session.navigate_device(nav, "SMRapidDescent", setup_id=30138, mode="observed")
```

下降有独立的上层触发体、方向和下层落脚面。规划站位先沿触发体前向的反方向退回半长的 60%，再核对上层投影和地面连通性。站位允许横向偏移。提示点可能悬在平台外，不能把它当作步行目标。30138 的提示点在触发体中心前方约 120 cm、上方约 30 cm。其他入口使用这个估计值，仍须核对现场标记和设备身份。

若接近时游戏已经接管移动，立即释放当前输入，交由落地观察流程处理，不再按 F。该分支只有离线测试。两次实机下降均由 F 触发。保留配置中的 `SMRapidDescent_AutoTriggerThreshold` 原值，其单位和具体判定条件尚未确认。

## 按目的地走

`session.navigate(nav, goal_cm, devices=["SMRapidAscent"], mode="observed")` 让规划器比较步行和设施连接。默认 `devices=()` 只走路，默认最多一次交接。需要多段时显式设置 `max_transfers`。可传入 `link_ids` 把执行限制在已选方向内。计划含范围外动作时不启动。单个测试如必须经过某个设备，应使用上面的 `navigate_device`。普通预览使用 `nav.plan(feet_cm, goal_cm, rapid_ascents="estimated")`。可叠加 `fixed_hooks` 与 `spline_hooks`。保持静态规划与现场许可分离，直接调用规划器不会按 F。

1. [首段适配](../../plans/silver_city/src/services/device_navigation.py)核对地图修订、入口和出口面，沿地面走廊每 25 cm 取高度。接近升跃时在最后一段直线上留出半个触发半径，最多 1 m，并检查是否仍在触发范围内。钩锁使用各自规划站位。
2. [分段执行](../../plans/silver_city/src/services/device_travel.py)在每个接近帧同时读取移动状态和互动。升降装置核对触发范围、配置号、模板号、实例、提示点和升降方向。钩锁站位用于寻找提示，沿当前走廊提前选中时可跳过剩余接近段。固定钩锁核对类型和补偿后的出口。线性钩锁只接受计划端部，距离不超过 250 cm 和全长 20% 中较小值，允许 2 cm 投影误差。正好挂在索端也有效。暂未选中时，从模型给出停止指令的那一帧开始转镜，边滑行边检测。
3. 匹配后 [DriveController](../../plans/silver_city/src/services/drive_controller.py) 立即释放移动输入、归零镜头，移交原采样器。交接不等角色停稳，不切换步态。用下一个有效帧确认同一目标和可用性，以最新脚底计算落点。在两帧间按实测速度与时间核对位移，仍检查路线版本、窗口、手动输入和最终帧年龄（不超过 90 ms）。每个方向单次行程只发一次 F，发送结果不明、未离地或落点不符时均不补发。
4. 离地后暂停地面跟随。连续 3 帧接地、停稳、互动解除且能移动和转镜后，复核预测面、35 cm 水平容差和 20 cm 高度容差。下降若水平误差超过 35 cm 且不超过 100 cm，仅当高度合格且仍在同一个出口面上时，记录 `position_ok=false`、`relocated=true` 并从实际落点重算。终点验收仍用 35 cm。落地后禁用刚使用的方向，再走剩余路段。普通地面跟随器仍拒绝跨层直连。
5. 连续控制保留 150 ms 失效松键。地面指令过期或采样超时时，只有确认释放、背景和同一代游戏状态后，才从新脚底有限次重算。静止转镜超时还要确认归零，再按绝对角度重算。手动中断、释放不明、F 结果不明不能触发这套恢复。
6. 可用 `on_event` 保存计划、步行、目标选中、按键前预测、按键时间、空中帧和落点。回调在控制线程上运行，避免阻塞。返回的 `walks`、`transfers`、`presses` 和终点误差可分开验收。提交后出错时，`TargetRuntimeError.detail` 会保留 `submitted_link_ids` 和 `completed_transfers`，两者分别表示已尝试的方向和已确认落地的方向。

## 按顺序经过多个装置

若一次实测需要覆盖多个方向，给 `nav.plan` 和 `session.navigate` 传入相同的 `via_devices` 列表。每个元素是完整的有向连接 ID。`link_ids` 仍然只限制允许使用的方向，普通寻路可以绕开它们。一个行程内每个方向只能使用一次。起点、装置之间和终点都由规划器求地面走廊，路线不要求逐点停留。

```python
via = [
    "SMHook|special:100001001001:30059|type3",
    "SMFP|special:100001001001:30073|B_to_A",
]
for kind, number in [("SMRapidAscent", 30145), ("SMRapidAscent", 30142), ("SMRapidDescent", 30138)]:
    device = f"special:100001001001:{number}"
    via.append(f"{kind}|{device}:trigger|{device}:target")

start = [142951.177497, 34710.247134, 32126.194961]
goal = [142625, 18755.000305, 31870.007324]
devices = ["SMHook", "SMFP", "SMRapidAscent", "SMRapidDescent"]
with NavigationPlanner(pc) as nav:
    preview = nav.plan(start, goal, via_devices=via, capabilities=devices, route_style="stable",
                       fixed_hooks="observed", spline_hooks="observed",
                       rapid_ascents="observed", rapid_descents="observed")
```

实机调用 `session.navigate(nav, goal, devices=devices, via_devices=via, max_transfers=len(via), hook_map=index, mode="observed", timeout_ms=197000)`。需要打开的规划器和与地图匹配的 `HookMap`。预览使用给定脚底，实机从当前脚底重新规划。只有确认落地后才移除已完成的方向，后续重算必须保留余下的顺序。单独使用 `nav.update` 时由调用方传入剩余列表，并在 `disabled` 里禁用已完成的方向。最后一段传 `via_devices=None, capabilities=[]`。

### 五次互动实机结果

2026-12-19，PC 客户端 1.0.0.36，主世界 1.0.0.28 v7，角色移动模型 `xyz-76eb9a6a46d5`。以上路线从开始回调到地面控制结束 83.03 秒。原计划地面长度 293.69 米，实际地面 XY 轨迹 283.63 米，未计入装置运动。五次各一次 F，均在计划面落地。无人工接管、战斗或失败重试。终点水平误差 29.00 cm、高度误差 6.27 cm。只覆盖本次路线和方向。

| 装置 | 发键前速度 | 首次匹配至提交 F | 落点水平误差 | 确认落地至下一次 W 或 F |
| --- | ---: | ---: | ---: | ---: |
| 固定点 30059 | 0.33 m/s | 53 ms | 0.05 cm | 0.47 s 后按 F |
| 滑索 30073 B → A | 静止 | 34 ms | 0.70 cm | 1.53 s 后按 W |
| 上升 30145 | 1.50 m/s | 54 ms | < 0.01 cm | 1.13 s 后按 W |
| 上升 30142 | 1.50 m/s | 30 ms | < 0.01 cm | 0.67 s 后按 W |
| 下降 30138 | 1.04 m/s | 42 ms | 0.70 cm | 0.63 s 后按 W |

固定点落地时已选中正确索端，跳过计划中的 3.06 米接近。按 1,127 个地面控制帧统计，平均水平偏差为 10.22 cm，95% 的偏差在 28.63 cm 以内，最大 39.60 cm。详细回执见[混合路线数据](../research/pc-five-device-route.json)。每个地面段首次和末次水平速度超过 10 cm/s 的帧之间没有静止帧。录像 21.88 秒确认滑索落地，22.93 秒恢复镜头控制，23.41 秒按 W。68.56 至 69.02 秒发生数次短暂走跑切换。录像基准为窗口录制起点，与导航起点相差约 0.71 秒。

### 落地预规划与同路线复测

设备执行器默认在确认离地后，利用装置动画时间准备下一段路线和地面高度。调用示例与上面相同。预规划只使用地图与按 F 前保存的预测出口。后台线程只调用离线导航接口。空中采样仍在原线程执行。

1. `nav.update(..., grounded=False)` 保留当前方向。`nav.prepare_landing` 在同一网格的独立规划器上计算候选路线，提前禁用当前和之前的方向。只在实际着地后才能替换活动路线。仅测单个装置且没有后续目标时不提前规划。
2. 原有的落地、停稳、互动解除、窗口和控制权检查全部保留。校验当前方向、版本、候选标识、目标、剩余顺序和出口面。实测脚底相对预规划起点需要满足水平 35 cm、高度 20 cm。重新从实际脚底裁剪第一段，只有同一走廊内端点完全一致的线段才能复用高度。未准备好或结果不匹配时仍按实际脚底规划。落地检查本身失败时继续按原规则停止。
3. 已核验落地状态足够新时，下一次控制沿用同一客户端、窗口和桥接代次的近期观测，重新建立本段的时间基准。只有下一帧仍为同一角色、脚底偏移不超过 2 cm、已接地且步态和控制权正常，才发送输入。历史记录不能单独触发输入。新的 F 仍要求重新确认选中对象。

2026-12-19 复测使用同一个 PC 客户端、模型、终点和五个有向连接。回到起点的移动与初始镜头校正不计时。两次起点水平相差 29.59 cm，初始镜头水平角相差 0.04°。每种条件各一次，详细结果见[实机对照数据](../research/pc-landing-prefetch.json)。

| 确认落地至下一次按键 | 原用时 | 预规划后 | 首条控制指令 |
| --- | ---: | ---: | --- |
| 固定钩 30059 → 滑索 | 472 ms | 50 ms | 按 F |
| 滑索 30073 → 升跃 | 1,534 ms | 522 ms | 51 ms 开始转镜，再按 W |
| 升跃 30145 → 第二次升跃 | 1,135 ms | 450 ms | 33 ms 开始转镜，再按 W |
| 升跃 30142 → 下降 | 667 ms | 34 ms | 按 W |
| 下降 30138 → 终点 | 633 ms | 51 ms | 按 W |

全程从开始回调到地面控制结束，用时 83.0333 → 79.4857 秒，减少 3.5476 秒（4.27%）。确认落地至下一次 W 或 F 的累计用时减少 3.3348 秒。其中包含两处调整行进方向的时间。计时起点是确认落地的回调，此前的触地滑行和等待互动解除不计入交接。全部五次预规划均在落地前完成，四个需要步行的后续控制段都复用了落地状态。终点水平误差 28.997 → 31.062 cm，两次均通过。地面段 95% 水平偏差 28.63 → 27.04 cm，最大偏差 39.60 → 42.53 cm。

每个完成的 `transfers[]` 项附带 `planning`，通过 `reused` 查看是否采纳候选，通过 `preparation_ms`、`ready_before_landing_ms` 和 `update_ms` 查看准备时间、提前量和落地更新耗时。`exit_plan` 事件也带这些字段。`walks[].resumed` 表示控制器是否沿用了落地观测。

## 移动中交接实测

使用 1.0.0.36 客户端、1.0.0.28 v7 网格和 `xyz-76eb9a6a46d5`。先测[固定点 30059](../research/pc-fixed-hook-30059.json)，再测[线性钩锁 30073 双向](../research/pc-linear-hook-30073.json)，随后在同一条索与 [30097 上升](../research/pc-interaction-ascent-30097.json)复测连续交接。[实测数据](../research/pc-device-continuous-handoff.json)保留按键前预测、原始入口和触发时机。

| 连续交接 | 匹配至请求 F | 请求前水平速度 | 按 F 至首次离地 | 落点水平误差 | 落地后 |
| --- | ---: | ---: | ---: | ---: | --- |
| 30073 B → A | 53.82 ms | 0 cm/s | 360 ms | 0.14 cm | 转身时已选中，跳过 5.08 m 接近段。滑完后续走 7 m，停稳误差 24.40 cm |
| 30073 A → B | 46.51 ms | 81.51 cm/s | 356 ms | 0.30 cm | 在松 W 后滑行期间转镜并挂入，落地后接约 14.94 m 的升跃接近段 |
| 30097 上升 | 51.60 ms | 150 cm/s | 107 ms | 0.01 cm | 距装置中心 1.84 m 时按 F，上升约 8.64 m 后恢复地面控制 |

三次都是控制中首次有效命中后用下一帧复核。计时从首次匹配采样的读数中点算到调用按键接口，未包含寻找目标、按住 F 和游戏动画。按键回执 `transfers[].timing` 提供 `from_selection_ms`、`final_sample_age_ms`、`speed_before_f_cm_s` 和 `stationary_before_f`。自动接管不产生按 F 计时。

30097 上层的 4.01 m 续走经过目标，滑行后停在目标外 51.36 cm，短距离修正未起步。用户再次处理战斗后，控制器连续读到 500 cm/s 上限，原识别未命中，未发送输入。现在只在两个限速都为 500 且同帧读取到行走模式关闭时识别为跑步。清敌后按新脚底规划 3.60 m，实测切至步行 150、恢复跑步 450，最终误差 32.69 cm。两次尝试分开记录。

固定点 30059 和下降 30138 曾实机通行，本轮连续交接对这两类采用旧帧回放。下降第 119 帧在 94.01 cm/s 时符合条件，第 120 帧可复核，未再按 F。固定点第 24 帧已停稳才出现有效提示，第 26 帧复核。两者尚未重新实测移动中按 F。

## 30138 实机下降和连续通行

PC 客户端 1.0.0.36，主世界 1.0.0.28 v7，提速模型 `xyz-76eb9a6a46d5`。先通过 [30142 上升](../research/pc-interaction-ascent-30142.json)到上层。第一次接近 30138 时发现提示标记偏离触发体中心，停止且未发 F。核实方向与提示坐标后再执行。

- [首次下降](../research/pc-interaction-descent-30138.json)按一次 F，下降 24.148 m。约 3.960 s 首次接地，4.160 s 首次静止。互动仍在继续，随后又前移约 15.8 cm。约 5.859 s 才停稳并恢复控制。落在面 6759600，原始地面投影水平误差 56.92 cm，超出 35 cm，首次执行报告 `device_landing_mismatch`。
- 以这次记录标定 30138。沿触发体的前向补偿 56.55 cm，再按入口实际横向偏移投影到同一出口面。其他装置继续使用各自地面投影。
- [第二轮实测](../research/pc-device-direct-30138.json)先经 30145，再由同一次按终点导航串联 30142 上升、30138 下降和下层续走。三个目标均已选中，均跳过专门转镜，各按一次 F。30138 下降 24.117 m，按键前保存的预测与实际稳定落点相差水平 0.29 cm、高度 3.72 cm。只有这一次独立复测，不能据此推断其他出口的误差。

| 装置 | 选中时水平夹角 | 选中通知至提交前复核 | 确认落地耗时 |
| --- | ---: | ---: | ---: |
| 上升 30145 | −14.65° | 28.79 ms | 4.609 s |
| 上升 30142 | −16.67° | 29.64 ms | 4.613 s |
| 下降 30138 | +1.55° | 23.07 ms | 5.956 s |

表中复核耗时不含走到触发范围、步行收尾和按住 F 的时间。下层续走规划约 3.93 m，进入终点范围时距目标 34.09 cm，停稳后为 39.74 cm。后续短距离修正未起步，报告 `navigation_no_stride` 并释放输入。下降和续走已验证，整段严格停车未通过。

从 30145 出口复核第二轮路线时可用以下调用。普通寻路允许选用其他符合条件的步行路线。

```python
with NavigationPlanner(pc) as nav:
    goal = [141747.86377, 18935.63385, 31865.56396]
    result = session.navigate(nav, goal, devices=["SMRapidAscent", "SMRapidDescent"],
                              mode="observed", max_transfers=2, fast_travel=False)
```

## 30145 实机验收

环境为 PC 1.0.0.36、主世界 1.0.0.28 v7。使用上次已验收的提速模型 `xyz-76eb9a6a46d5`，未替换项目默认权重。参见[实测记录](../research/pc-interaction-ascent-30145.json)。本次实机调用的是指定上层目的地、仅允许 30145 的 `session.navigate`。新加的自动选点入口在同一起点离线复算得到相同选择。

- 起点脚底为 [141509.45, 30292.31, 32337.10] cm，最近的 30096 直线约 30.4 m，当前地图找不到纯步行通路。30145 接近路线为 136.36 m，另有 4.5 m 的上层步行计划。
- 实机分三次运行。第一次采样间隔约 152 ms，已释放 W 和 Shift。第二次从停稳位置重算，走到距装置 92.08 cm 处，转镜过程中桥接超时，归零确认成功。两次都没按 F。第三次重新瞄准并确认，按一次 F 后自动升跃、重新定位和续走。没有在同一次启动中从最初起点全程无中断跑完。
- 互动实例 327、提示点 73、配置号 30145，按键前水平和俯仰误差约 −0.91°、+0.23°。按 F 后 3.210 s 首次接地，3.960 s 读到停稳，4.511 s 互动解除，4.611 s 完成连续确认。脚底升高 10.992 m。落在预测面 6683908，水平误差 0.0012 cm，实测高度低 1.32 cm。上层续走后水平误差 23.04 cm、高度误差 1.46 cm，已释放输入并恢复普通跑。
- 70004 的历史记录出现过空中静止，30145 则在接地后仍被互动占用，两者共用同一完成条件。固定点 30026、30071 及 10179 双向记录已离线复核身份、落脚与续走。

## 构建和覆盖范围

```powershell
$source = 'plans/silver_city/data/extracted/pc-1.0.0.25/navigation'
$env:GRAYBOX_NAV_SOURCE = (Resolve-Path 'plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7').Path
.venv/Scripts/python.exe -B -X utf8 plans/silver_city/reproduction/python/export_rapid_ascents.py $env:GRAYBOX_NAV_SOURCE $source
.venv/Scripts/python.exe -B -X utf8 plans/silver_city/reproduction/python/export_rapid_ascents.py $env:GRAYBOX_NAV_SOURCE $source --descent
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q tests/test_silver_navigation.py tests/test_silver_device_travel.py tests/test_silver_drive.py
```

生成独立的 `navigation-rapid-ascents.json` 和 `navigation-rapid-descents.json`。源配置目录需保留 `.work/logic`，运行时不需要原始资产。预览可同时使用 `rapid_ascents="observed"` 和 `rapid_descents="observed"`。指定 `"estimated"` 会将未实测的可用连接也纳入比较。

- 上升共 355 条配置，314 条有双端锚点，309 条可预览。实测 70004、30145、30142、30097，按各自按键到停稳且互动解除的时长估时。其他入口暂用 6.071 秒作为估计值。
- 下降共 34 条配置，32 条有双端锚点。入口或出口投影排除 2 条，上层站位连通性排除 3 条，剩余 27 条。30138 为实测，其他 26 条暂用 5 秒估时。两类设施均已按各自入口与出口离线复核普通规划和指定连接规划。任意起点到入口的地面可达性需要另算。
