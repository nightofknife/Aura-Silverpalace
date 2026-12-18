# PC 互动目标直读和升跃落点复核

适用于本项目的 Windows PC 会话。互动观察默认关闭，不发键鼠事件，不读取屏幕，不消耗游戏事件队列。实机验证使用 1.0.0.33，静态对照使用 PC 1.0.0.28 的 v7 主世界。字段含义和验证范围见[实测摘要](pc-interaction-ascent.json)。

## 读取

从仓库根目录，在能使用现有桥接的终端执行。第一条只读一次，第二条只在状态变化时输出，第三条同时取得位姿和完整证据。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py tools/silver_info.py interaction
& $py tools/silver_info.py interaction --hz 20 --follow --changes-only
& $py tools/silver_info.py motion --interaction --hz 20 --duration-ms 2000 --samples
```

持续观察用 Ctrl+C 结束。权限被拒绝时会显示 `motion_access_denied`。切换进程、窗口或服务后不要沿用旧编号。客户端未处于普通大世界、暂停、光标显示、数据超期或时钟重复时，不能把上一帧的许可沿用到当前时刻。命令行 `ok` 表示读取情况，提交互动前要核对具体状态。

已有会话时，单次使用 `session.interaction_state()`。持续读取使用同一个采样器，脚底、视角、选中项及许可来自同一轮桥接查询。现有 `session.drive_character(..., interaction=True)` 也可把观测传给调用者的策略，不会自行触发互动。

```python
sampler = session.motion_sampler(interaction=True)
for state in sampler.stream(hz=20, duration_ms=2000):
    item = state["interaction"]
    print(item["selection"], item["kind"], item["selected_id"], item["usable"])
```

| 观测 | 解释 |
|---|---|
| `selected` | 已确定目标。用 `id_type` 区分互动实例和移动提示点。是否可用单看 `usable` |
| `none` | 已观测到没有当前选择，或正在执行特殊移动且无新选择。可用为假 |
| `unique_valid` | 只有一个有效提示，缺少选中证明。保留候选信息，选中 ID 和许可留空 |
| `ambiguous` | 选中证据冲突、多个同类有效目标无法消歧或超过检查上限 |
| `unknown` | 数据、场景或角色不满足判断条件。不能当成附近没有物体 |

`usable` 使用三值。真表示本次读取的许可条件通过，假表示观测到禁用或无选择，空表示无法判断。原始证据用于复核，不可以简化成看见一个坐标就按键。位置变化和读数失效都可能发生在读取与后续输入之间。

## 两种钩锁

固定点钩锁对准一个锚点。玩家确认，线性钩锁整条线都可以挂入，勾上后会沿线移动。这里的“线性”表示沿指定轨道通行，轨道本身可以弯曲。运动网络仍然只负责角色在地面上的移动。下方转镜头对照只验证选中。随后从两端分别按一次 F 的结果见[线性钩锁 10179 的双向实测与落点预测](pc-linear-hook.md)。

PC 1.0.0.33 原地转镜头，主动在固定点和线性钩锁间切换，并转向空白区域。[实测对照](pc-interaction-hooks.json)最后 33.50 秒内脚底位移为 0，671 帧中，固定点选中 122 帧、线性钩锁选中 347 帧、无选中 202 帧。共 22 次状态转换。两种提示有效时 `GetCurrentHookID()` 均返回 −1，该值不能独自表示瞄准目标。

本次用实际缓存回放校准选中逻辑。特殊移动的有效集合只有一个点，状态为有效，导航类型和坐标完整，并且没有普通菜单选中项冲突时，返回 `source="valid_prompt"` 与 `id_type="move_point"`。读到的是当前有效的瞄准提示。提示本身不能保证成功挂入。仅有一个候选而其他证据不齐时，保留 `unique_valid`。同一实例的坐标随着瞄准变化时，仍视为同一条线。

| 类型 | 本次提示点 ID | 离线候选编号 | 完整采样中有效帧数 | 对应几何最大距离 |
|---|---:|---:|---:|---:|
| 固定点钩锁 `hook` | 186 | 10178 | 175 | 0.48 cm |
| 线性钩锁 `spline_hook` | 187 | 10179 | 648 | 0.61 cm |

从完整的 2,464 帧里，另外读到 202 帧无选中、1,438 帧光标显示导致不确认许可、1 帧时钟重复。提示点 ID 只在当前会话中解释。10178 和 10179 来自地图几何匹配，始终放在独立的 `map_match`，不会冒充客户端读数。

### 可选地图匹配

本机已生成 `dist/silver_city/pc-interaction-20261218/hook-map-v7.json`。可用下面的命令将选中点和离线编号一起输出。

```powershell
$py = '.\.venv\Scripts\python.exe'
$index = 'dist/silver_city/pc-interaction-20261218/hook-map-v7.json'
& $py tools/silver_info.py interaction --hook-map $index --follow --changes-only
```

首次构建时传入地图目录、保留了 `.work/logic` 的配置来源目录和一个尚未存在的输出文件。两份导出的钩锁配置必须相符。本轮使用 1.0.0.25 原表和 1.0.0.28 v7 的同一批候选，不能据此推定任意客户端版本都兼容。

```powershell
$base = 'plans/silver_city/data/extracted'
& $py plans/silver_city/reproduction/python/export_hook_index.py "$base/pc-1.0.0.28/navigation-obstacles-v7" "$base/pc-1.0.0.25/navigation" $index
```

用 [HookMap](../../plans/silver_city/src/services/interaction_map.py) 加载一次，通过 `index.match(state)` 对照，不调用桥接。固定点使用钩挂坐标，线性钩锁使用全长三维折线，按约 10 cm 的曲线间距取样。只接受同类型、唯一、在 2 cm 误差内的对象。映射失败不改变游戏实时选中及可用标志。

线性钩锁返回 `map_match.track`。其中 `attach_cm` 表示当前提示投影到曲线上的位置，`from_a_cm` 和 `from_b_cm` 表示沿线距两端的距离，`fraction` 从 A 端的 0 到 B 端的 1。端点顺序由配置给出，`travel_direction` 在实测确认前留空。多段重合时可以确认是哪条线，但无法区分进度的字段留空。10179 的全长约 27.16 m，实测 20 个不同提示坐标投影后距 A 端约 0.004–3.439 m。

离线检查覆盖 684 个固定点和 93 条线。将所有采样顶点、相邻中点取整模拟读数后，共 42,931 次曲线位置查询都匹配了所属轨迹。其中 13 次无法唯一判断沿线进度，保留空值。这是几何回放，不是全图实机通行验证。

## 为什么保留多个 ID

实测升跃装置旁的普通菜单没有选中项，当前钩索查询返回 −1。同时特殊移动维护的有效点集合中仅有提示点 177，状态为 2，导航提示类型为 1。三个已创建升跃装置中只有 70004 对应本次有效事件 10。两边在同次查询中相互印证，返回以下结果。

| 字段 | 本次读数 | 作用 |
|---|---:|---|
| `selected_id`、`runtime_id` | 344 | 游戏当前创建的互动对象。重新加载可能改变 |
| `point_id` | 177 | 当前特殊移动提示点 |
| `setup_id` | 70004 | 与区域 100001002005 的地图配置关联 |
| `evidence.template` | 241503101 | 一组升跃装置共用的类型编号 |
| `usable` | true | 本次有对应有效事件、有效提示且没有观测到动作接管或阻挡 |

[只读查询](../../plans/silver_city/src/services/interaction_query.py)仅取游戏已维护的字段及只读查询结果，不调用更新、选中、出队、执行或点击方法。[判定逻辑](../../plans/silver_city/src/services/interaction_state.py)将本次目标和许可一起解释。普通菜单核对选中实例、显示行、句柄、活动数据和退出标志。普通互动菜单的正例仍需单独实机验证。

## 升跃实测

142.31 秒的被动观测共 2,844 帧，1,749 帧可用，两段各 125 帧没有选择，844 帧因光标显示不确认权限，另有 1 帧重复时钟。两次离开与靠近均正确清空并恢复选择。读数耗时中位 15.16 ms，P95 23.26 ms。与此前广场测试的实际场景和帧率不同，不宜直接相减估算额外开销。

随后按用户要求，在预存地图预测并连续核实目标后，单独向后台游戏投递一次 F。投递本身在本地实测脚本中，公共观察接口没有按键功能。以发出按键的单调时刻为零，下列是首次观察到的相对时间。按住和松开用时约 101 ms，前 101 ms 内没有采样，不能据此推断精确触发延迟。

| 相对时间 | 实机读数 |
|---:|---|
| 0.126 s | 已经处于特殊移动，离地，普通移动许可信号仍然为真 |
| 2.575 s | 观察到最高脚底 Z 约 36,389.52 cm |
| 4.777 s | 脚底在 Z 36,109.08 cm，达到静止条件，但仍未接地 |
| 5.270 s | 特殊移动标志解除，进入下落 |
| 5.871 s | 首次重新接地 |
| 6.071 s | 接地后停稳 |

运行后共读取 240 帧，包含一个重复时钟样本。其余样本中有 102 帧的特殊移动标志为真，同时 `control.can_move` 仍为真。仅凭普通移动许可无法判断这次动作结束。实际从入口脚底上升 29.23 米。装置配置目标的 XY 与最终实测只差约 0.003 cm，但 Z 比实际脚底高了 160.78 cm。动画末段与最终接地点需要分开理解，单次观测无法确定是设计效果还是客户端缺陷。

| 坐标来源 | X cm | Y cm | Z cm |
|---|---:|---:|---:|
| 装置配置目标 | 74987.203 | 72843.271 | 36106.932 |
| 按键前保存的步行面预测 | 74987.201 | 72843.274 | 35957.166 |
| 角色最终脚底 | 74987.203 | 72843.268 | 35946.150 |

## 离线匹配

[落点函数](../../plans/silver_city/src/services/interaction_landing.py)在控制回调之外接收已有的 `nav.connections(surface)` 结果，按类型、配置身份与入口位置匹配。相同 XY 有三层候选，按键前保存的出口面为 5642347，事后从实测脚底独立定位也命中 5642347。水平误差 0.0059 cm，垂直误差 11.02 cm。这个偏差只描述这一处。不能把它当作其他装置的统一修正量。

```python
from plans.silver_city.src.services.interaction_landing import predict_landing, check_landing

# before 和 after 为互动前后两条包含互动字段的完整观测，nav 使用明确版本的地图。
start = nav.locate(before["pose"]["feet_xyz_cm"])
if start["status"] == "ok":
    forecast = predict_landing(before, nav.connections(start["surface"]))
    if forecast:
        actual = nav.locate(after["pose"]["feet_xyz_cm"])
        result = check_landing(forecast, after, actual)
```

这里只提供位置预测与落稳复核。触发、动作中断、重新定位以及路线授权是不同环节。不得用一次成功自动放行所有升跃连接。原始回执和预测保存在本机 `dist/silver_city/pc-interaction-20261218/`，仓库仅收录必要的复核数据。
