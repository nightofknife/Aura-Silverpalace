# PC 类型 3 固定点钩锁规划

2026-12-19，主世界 `SP_OW_Main`。类型 3 固定点钩锁以有向的 `SMHook` 段接入 [NavigationPlanner](../../plans/silver_city/src/services/navigation_planner.py)。每个已接入的钩点都有起钩站位、镜头瞄准点、补偿后的预测停点和续走面。类型 0、1、2 保持原样。[线性钩锁](navigation-spline-hooks.md)单独按 `SMFP` 规划。

## 调用

在项目根目录运行。示例从 30026 附近的下层走向起钩站位，再从上层落脚处走到目的地。脚底和目标均为世界 XYZ 厘米，Z 向上。无参构造仍选择历史 1.0.0.25 地图，下面显式使用 v7。

```python
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

data = "plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7"
start = [144655.09, 29818.03, 32823.83]
goal = [142061.60, 29528.28, 33688.46]
with NavigationPlanner(data) as nav:
    catalog = nav.fixed_hooks(30026)
    route = nav.plan(start, goal, map_version="1.0.0.28", grounded=True,
                     route_style="stable", fixed_hooks="observed")
    if route["status"] != "ok":
        raise RuntimeError(route)
    approach, hook, tail = route["segments"]
    print(hook["link_id"], approach["end"]["aim_xyz_cm"], hook["end"]["feet_cm"])
    print(approach["length_cm"], hook["estimated_seconds"], tail["length_cm"])
```

- `fixed_hooks="observed"` 仅比较当前网格上的历史实测站位。`fixed_hooks="estimated"` 还会比较静态推算的站位。可与 `spline_hooks` 同时使用。规划器也允许选择更合适的其他钩点或步行路线。显式指定 `capabilities` 时，需包含 `"SMHook"` 才能考虑类型 3，空列表强制纯步行。
- `nav.fixed_hooks()` 返回 `links` 和 `unplaced`。按配置号查询时附带完整几何。使用完整的 `device` 和 `link_id` 区分对象，例如 `SMHook|special:100001001001:30026|type3`。提示 ID 可能变化。按 `nav.connections(surface)` 可发现该局部区域内的入口。
- 预览段与使用了预览段的路线均带 `planning_only=true`。默认不启用预览。只有调用方另外提供对应能力和最新 `link_states[link_id]` 才能按已核验状态规划。状态需包含 `verified=true`、`available=true`、正数 `seconds`、当前 `mesh_revision` 和 `fixed_hook_revision`。可选 `requires` 和 `ready_in_ms`。显式不可用或过期的状态优先，预览不会覆盖。用 `disabled=[link_id]` 屏蔽单个方向。规划和查看器均不发送游戏输入。
- `probe` 仅检查首段地面走廊。离地时调用 `nav.update(rev, feet_cm, grounded=False)` 保留 `pending_link`。等互动解除、重新接地且停稳后，用真实脚底和 `grounded=True` 重新规划。使用新版本继续走，旧版本作废。每次更新都应重新提供有效状态。固定点的连接修订变化也会要求重新定位。

## 38 cm 补偿

设起钩脚底的水平位置为 S，配置字段 `SMHook_DesiredLocation` 的水平位置为 T，预测停点为 **T + 38 × (T − S) / ‖T − S‖**。只调整水平位置。规划时用所选起钩站位，有实测的用原始起钩坐标。镜头单独瞄准 `SMHook_HookableLocation`，不参与补偿计算。水平向量退化时没有可用方向。

1. 用 XY 0.5 cm、Z 45 cm 的窗口定位配置目标，记录 `geometry.base_surface` 和 `geometry.base_feet_cm`。保留原始 `configured_target_cm`。
2. `expected_feet_cm` 使用补偿后的 XY，Z 保留配置目标下方或附近的原投影高度，用于与实测比较。补偿后的坐标再次查面，水平容差 0.1 cm、高差容差 20 cm。跨相邻面时，同时核对直线没有越界、沿地面移动能到目标面。无可用面时不改选其他楼层。
3. `end.feet_cm` 和目录中的 `landing_cm` 为补偿后重新投影到地面的坐标，包含坡面引起的 Z 变化。下一段步行从这里开始。v7 有 21 条连接需要切换到相邻步行面。
4. 实际站位偏离计划时，在按键前用 `predict_fixed_landing(state, index, planner=nav)` 复核选中对象和补偿后的面。该函数来自 [interaction_landing.py](../../plans/silver_city/src/services/interaction_landing.py)，`index` 使用[含落点的 HookMap](../research/pc-interaction-read.md#固定点钩锁的候选落点)。原始预测可用 `nav.fixed_landing(device, feet_cm)` 离线重算，不切换路线。确认设备、连接、版本和停点都与计划相符后才适用原路线。未传规划器时，仅按当前脚底计算水平补偿，`surface_basis="base_projection"` 表示尚未复核是否换面。
5. 停稳后调用 `check_landing(prediction, state, nav.locate(actual_feet))`。首次读到接地后，两次实测仍各向前移动 32.73 和 35.52 cm，不能从首次接地位置再加一次 38 cm。

## 30059 接近和落地续走

PC 1.0.0.36 按[设备执行流程](navigation-device-travel.md)规划约 190.87 m 步行，距起钩站位 10.39 cm 时转镜搜索。选中类型 3 的 30059 后发一次 F，按下至确认落地 1.56 秒，脚底升高 5.43 m，补偿后水平误差小于 0.01 cm，实测高度低 4.73 cm。落地后从实际脚底继续走约 3.12 m 到 30073 的 B 端，停稳误差 6.84 cm。参见[按键前预测和实测回执](../research/pc-fixed-hook-30059.json)。此次固定点实机起钩时角色已停稳。

## 早期验收记录

PC 1.0.0.36 的两次静止起钩均在 1.0.0.28 v7 上复现。[30071](../research/pc-fixed-hook-30071.json) 用于提出补偿量，[30026](../research/pc-fixed-hook-30026.json) 在按键前已单独保存补偿预测。各回放 330 帧。实测只覆盖起钩至停稳，接近和续走为离线规划。步行估时按 450 cm/s，不含瞄准和等待。

| 钩点 | 补偿后水平误差 | 实测减预测高度 | 接近 | 按 F 至停稳 | 续走 | 全段估时 |
|---|---:|---:|---:|---:|---:|---:|
| 30071 | < 0.01 cm | +0.85 cm | 11.51 m | 1.414 s | 10.26 m | 6.25 s |
| 30026 | < 0.01 cm | +6.19 cm | 9.86 m | 1.643 s | 10.99 m | 6.28 s |

以上两条分别验收。v7 在 30071 停点到 30026 站位间返回 `coverage_unknown`，没有拼接成连续双钩路线。单次坐标差值不代表全图精度。

- v7 的 396 个类型 3 中，330 个配置目标能投影，214 个有可规划的完整连接。其中 3 个为 `pc_observed`，211 个为 `estimated`。逐个用各自站位和落脚点规划，214 组均选中相应钩点。向两侧扩展后，209 组选用原钩点（206 组两侧均有非零步行段），3 组选用其他钩点，2 组直接步行。
- 未接入的 182 个中，104 个没有合适起钩站位，57 个高度未确定，9 个同列无步行面，7 个落点太靠边，5 个前移后没有通过地面检查。缺少资料的点保留原因，不认定实际不可通行。
- 未实测点从钩挂坐标向周围采样。将配置的 `ValidSteradian1/2` 暂按方向向量与立体角解析，在各方向附近搜索最近的下层步行面，同时参考可选 `ValidCheckDistance`。采样方位 ±60°，间隔 7.5°，半径每 50 cm 取一次，三维瞄准距离不超过 11 m。配置目标到站位的高度差范围为 1.8–10 m。起钩和落脚的最小步行面余量为 45 和 25 cm。每个钩点保留一处站位，优先选开阔、接近主方向的位置。未实测时长暂按 0.5 秒加站位到目标的三维距离除以 960 cm/s 估计。以上是建图假设，尚未验证全图遮挡、角色姿态、可见性及动态条件。

## 复现

原始步行包和 404 条基础连接保持不变。新文件 `navigation-fixed-hooks.json` 绑定地图、移动配置及独立修订。缺少该文件的地图仍能规划步行。使用项目 Python 环境、Node 22 和已安装依赖的 `map-viewer`。源目录需保留 `.work/logic`。

```powershell
$env:GRAYBOX_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
$env:GRAYBOX_NAV_SOURCE = (Resolve-Path 'plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7').Path
$base = 'plans/silver_city/data/extracted/pc-1.0.0.25/navigation'
$scripts = 'plans/silver_city/map-viewer/scripts'
$report = 'dist/silver_city/pc-navigation-fixed-hooks'
node "$scripts/build-fixed-hooks.mjs" $env:GRAYBOX_NAV_SOURCE $base
node "$scripts/check-fixed-hooks.mjs" $env:GRAYBOX_NAV_SOURCE $report
$env:GRAYBOX_VIEWER_OUTPUT = "$report/viewer"
node "$scripts/build.mjs" --pc
& $env:GRAYBOX_PYTHON -m pytest -p no:cacheprovider -q tests/test_silver_navigation.py tests/test_silver_interaction.py
```

查看器可搜索 30026 或 30071，点“查看两端”核对起钩位置、镜头瞄准、配置目标及补偿后的落脚面。示意线不代表空中轨迹。全图验收见 `fixed-hook-check.json`，三条带走廊和落地更新的回执为 `cross-30026.json`、`cross-30071.json` 和 `cross-30059.json`。
