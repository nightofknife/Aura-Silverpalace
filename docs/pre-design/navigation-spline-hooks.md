# PC 线性钩锁端点规划

2026-12-18。已接入 [NavigationPlanner](../../plans/silver_city/src/services/navigation_planner.py) 和 PC 地图查看器。接近时读取当前选中的端部，完整滑向另一端，再从实际落脚面续走。每条线只有配置允许的 A → B 和 B → A 两种可能方向，不设中间站点。规划不发送任何游戏输入。

2026-12-19 在 PC 1.0.0.36 增加 [30073 的双向实测](../research/pc-linear-hook-30073.json)。第一次 B → A 落地后遇敌，用户清敌后按新脚底续走，距目标 20.39 cm。A → B 完成接近、挂入、滑行、约 5.34 m 的落地续走，停稳误差 11.43 cm。后续[连续交接复测](navigation-device-travel.md#移动中交接实测)中，两向分别在索端附近挂入，均一次按 F 成功。

## 快速使用

以下坐标位于两个不同平台，主动指定已校准的 PC 1.0.0.28 v7 网格。脚底坐标单位为 cm，Z 向上。PC 1.0.0.33 是实测客户端版本。无参构造仍打开历史 1.0.0.25 网格，该网格没有 10179 的实测连接。

```python
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

data = "plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7"
a = [77159.177653, 79819.698079, 36250.493368]
b = [81283.452148, 79970.430908, 35505.827026]
with NavigationPlanner(data) as nav:
    hooks = nav.spline_hooks(10179)
    for start, goal in [(a, b), (b, a)]:
        route = nav.plan(start, goal, map_version="1.0.0.28", grounded=True,
                         route_style="stable", spline_hooks="observed")
        if route["status"] != "ok":
            raise RuntimeError(route)
        approach, hook, tail = route["segments"]
        print(hook["link_id"], hook["aim_xyz_cm"], hook["end"]["feet_cm"])
        print(approach["length_cm"], hook["estimated_seconds"], tail["length_cm"])
```

| 规划方向 | 步行接近 | 按 F 至停稳 | 落地后步行 | 整段估时 |
|---|---:|---:|---:|---:|
| A → B | 15.28 m | 5.344 s | 8.14 m | 10.55 s |
| B → A | 8.13 m | 5.114 s | 17.65 m | 10.84 s |

钩锁时间来自[两次独立实测](../research/pc-linear-hook.md)。这里的完整路线是离线规划，步行按现有 450 cm/s 估时，不含额外对准和等待时间。两侧只走地面均返回 `coverage_unknown`。手动禁用一个方向时，另一个方向不受影响。

## 调用约定

- `nav.spline_hooks()` 返回所有已接入方向的简表和 `unplaced`。传入数值配置号时附带该设备的轨道几何。实际身份使用完整的 `device` 和 `link_id`，例如 `SMFP|special:100001002006:10179|A_to_B`。`nav.connections(surface)` 在同一局部区域列出入口。
- `spline_hooks="observed"` 仅纳入该网格有实测的方向。`spline_hooks="estimated"` 也考虑静态推算方向。二者都保留与纯步行比较的机会。显式传入 `capabilities` 时需含 `"SMFP"`，空列表强制纯步行。改道时可用 `disabled=[link_id]` 屏蔽单向连接，或在 `update` 传 `spline_hooks=None` 关闭预览。
- 如果采用仅按历史或模型加入的钩锁，路线和相应动作段会带 `planning_only=true`。目录中的 `verified=false` 表示没有本次运行许可。`evidence="pc_observed"` 表示这条线的这个方向有历史实测，`"estimated"` 表示只有推算。任何方向都要在发键前复核互动选中、可用性、身份和挂入端。
- 不传预览选项时，保持原有[特殊动作条件](navigation-offline.md)。真实许可必须由调用者在每次规划或更新时提供 `capabilities=["SMFP"]` 和 `link_states[link_id]`，包含 `verified`、`available`、正值 `seconds`、`mesh_revision`，以及当前 `nav.info["spline_hook_revision"]` 的同名字段。可选 `ready_in_ms` 和 `requires`。显式状态优先于预览，过期、不可用或未通过复核时不会用静态候选覆盖它。
- 两个步行段中间单独返回 `kind="SMFP"`。前一段的 `end.feet_cm` 是地面站位，`end.aim_xyz_cm` 是空间瞄准点，和动作段的 `aim_xyz_cm` 一致。动作段的 `geometry.rail_cm` 是从目标挂点到出口的有向索线，非脚底路径。禁止把整条索线拼成普通地面拐点。动作段的 `end.feet_cm` 是停稳位置在目标面的投影，`observation` 保留实测两端脚底。
- `probe` 只检查首段步行。离地时 `update(..., grounded=False)` 返回 `airborne` 和 `pending_link`。特殊移动解除并接地停稳后，按实际脚底调用 `update(..., grounded=True)` 重新定位并规划，旧版本失效。执行层仍需检查落点和楼层，处理阻挡或偏离。地面控制器的单段检查保持原样。

## 全图结果及范围

PC v7 主世界网格修订为 `050cf0d463106a76454c5a264c6062d62edad436c4b11eecd0a1c3960e4fe8a7`，独立钩锁索引修订为 `ff27a75f55a596b16b00d222353fc4fca23355e034057b27d891085de93ab6c0`。原有网格、步行连接和 404 条配置连接不变。

- 93 条曲线共 186 个方向。44 条可双向规划，15 条可单向规划，34 条未找到完整连接。103 个已接入方向中，4 个有实测，99 个为预估。35 个方向缺少合适入口站位，48 个缺少可靠落脚点。未纳入的方向仍可在目录查询原因，实际能否通行未知。
- 全部 103 个方向以各自站位和落脚点作起终点均选中了对应钩锁。向两侧延长后，103 组都得到路线，其中 101 组用钩锁，130001 两个方向均选择步行。10179 和 30073 各两个方向的回放均检验了首段更新、离地、落地续走和旧版本作废。
- 离线生成时比对地图和源表中钩锁配置，读出主曲线和可选反向曲线，分别核对编号、方向及端点。通行只从端点附近建立。10179 和 30073 沿用各自实测站位、瞄准点和落脚点。10179 反向落点离初次出发站位有 2.77 m。其他线在端部外侧搜索有余量的可站面，用距该端约 1.75 m 或全长 10% 中较小值作瞄准点。
- 瞄准用原样条单独求值。将 186 个方向的瞄准位置取整到厘米，以[原有互动索引](../research/pc-interaction-read.md#可选地图匹配)回查，均匹配到原设备和正确端部，最大偏差约 0.70 cm。仅用 50 cm 显示线段插值会导致 50122 的反向点偏离 6.73 cm。这个检查只能验证坐标，不能证明可见或可用。
- 未实测的出口用末端切线和去程离索速度估算下落，从不同高度的步行面中求首次接地，再核对滑行后的站立面。站位与落地只考察索端下方 2.35–7 m 的局部范围。这个窗口是筛选假设。地图缺失、遮挡、异形出口、动态物体、各线不同速度曲线或游戏选向规则均可影响结果。地图没有完整的角色碰撞回放，推算线路不能当作实测通路。

## 复现

在仓库根目录运行，需要项目的 Python 环境、Node 与已安装依赖的 `map-viewer`。源目录需要保留 `.work/logic`。生成文件 `navigation-spline-hooks.json` 单独保存，载入时校验地图、源移动表、方向摘要和两端步行面。没有该文件的旧包仍可用于普通步行。

```powershell
$env:GRAYBOX_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
$env:GRAYBOX_NAV_SOURCE = (Resolve-Path 'plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7').Path
$source = 'plans/silver_city/data/extracted/pc-1.0.0.25/navigation'
$report = 'dist/silver_city/pc-navigation-hooks'
$scripts = 'plans/silver_city/map-viewer/scripts'
node "$scripts/build-spline-hooks.mjs" $env:GRAYBOX_NAV_SOURCE $source
node "$scripts/check-spline-hooks.mjs" $env:GRAYBOX_NAV_SOURCE $report
$env:GRAYBOX_VIEWER_OUTPUT = "$report/viewer"
node "$scripts/build.mjs" --pc
& $env:GRAYBOX_PYTHON -m pytest -p no:cacheprovider -q tests/test_silver_navigation.py tests/test_silver_hook_flight.py
```

在本机查看器的“定位道具”搜索 10179，选择方向，点击“查看两端”。黄色点为出发站位，青色圈为落脚，虚线示意经瞄准点、索线到落脚的顺序。完整规划回执按设备号和方向命名，如 `cross-30073-A_to_B.json` 和 `cross-30073-B_to_A.json`，全图检查见 `spline-hook-check.json`。
