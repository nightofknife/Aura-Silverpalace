# 白银之城实时移动状态采样

2026-12-15 · PC 1.0.0.26 · 已在运行中的 `pointer_006` 服务验收。采样器只通过现有本地桥接读取游戏数据，前后台使用同一条读取路径。不截图、不比对图标、不收起快捷栏、不发键鼠输入，也不切换服务。Windows 权限要能访问该服务。

## 快速使用

从仓库根目录运行。前两条命令分别获取 2 秒汇总和持续 JSON 行流，第三条通过 Aura 获取全部样本。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py tools/silver_info.py motion --hz 20 --duration-ms 2000
& $py tools/silver_info.py motion --hz 20 --follow
& $py cli.py run silver_city tasks:silver_motion_state.yaml --inputs '{"hz":20,"duration_ms":2000,"include_samples":true}'
```

- 命令行 `--follow` 持续输出到 Ctrl+C，`--stream` 逐行输出到限定时长，`--samples` 在汇总里附带 `states`。汇总默认只保留统计和 `latest`。采样频率为 1–60 Hz，默认 20 Hz。时长默认 1000 ms，命令行单批最多 60 秒，Aura 单批最多 15 秒。单次读取时限用 `--read-timeout-ms` 调整，默认 250 ms。
- [Aura 任务](../../plans/silver_city/tasks/silver_motion_state.yaml)使用共享只读操作，结果位于 `run.detail.final_result.user_data.motion`。检查 `ok`、`quality_counts`、`resets` 和 `latest.quality`。`ok` 只描述最后一次读取是否有效。数据不完整时仍能查看已知字段。
- 若启动了多个游戏实例，使用 `tools/silver_info.py --pid 进程号 motion` 或 `AURA_INFO_PID` 指定目标。流绑定后不自动改选其他进程。`--backend mock` 仅用于离线测试，来源标为 `mock`，不会标为可供在线执行的状态。

在代码里可复用同一个采样器。每次 `sample()` 立即读取一份。需要角速度和停稳结论时，使用一段连续历史。

```python
from plans.silver_city.src.actions.motion_actions import build_motion_sampler

sampler = build_motion_sampler()
for state in sampler.stream(hz=20, duration_ms=2000):
    velocity = state["velocity"]
    if velocity is not None:
        print(state["sample"]["ms"], velocity["xyz_cm_s"], state["support"])
```

已有会话时可用 `session.motion_sampler()`。把同一对象作为 `motion_sampler=` 参数传给 `session.move_character(...)`，移动控制器会把自身的位姿读取同时提供给采样器。此时可用 `sampler.latest()` 或 `sampler.recent()` 读取结果，无须再起一个轮询循环。移动任务本身仍沿用既有输入前置检查。独立采样不经过移动任务、截图后端或输入锁。

## 如何解释一条状态

| 字段 | 证据和使用方式 |
| --- | --- |
| `sample` | 进程内单调时间中点、读取耗时、顺序号、采样代次、服务代次和游戏时间。游戏时间不是帧号，`game_tick` 未取得 |
| `pose` | 脚底和角色中心世界 XYZ，单位 cm。角色和镜头 yaw、镜头 pitch 单位为度。移动方向投影使用镜头 yaw |
| `velocity` | `source=game` 使用角色三轴速度，水平合速度、沿镜头前方和右方的速度均为 cm/s。可比较 `feet_delta_cm_s`。游戏速度缺失时，足够的连续样本可产生 `source=feet_delta`。角速度来自相邻时间窗口的姿态差 |
| `support` | 直接读取接地、下落及移动组件模式。实测 `mode_code=6`、`custom_code=0` 在地面与跳跃时都能出现。优先用 `grounded` 区分离地，用 `vertical_trend` 区分上升和下降。地面模式 `walking` 可以包含静止、缓行或奔跑 |
| `control` | 游戏暂停、本机角色归属、玩家控制、光标显示、移动及视角输入屏蔽和角色的[跳跃许可](https://dev.epicgames.com/documentation/en-us/unreal-engine/API/Runtime/Engine/GameFramework/ACharacter/CanJump?application_version=5.4)。`can_move` 和 `can_look` 是这些读数的保守组合，不能保证具体动作一定产生位移 |
| `world` | 当前读到关卡名 `SP_OW_Main`。独立的实例号、多边形和楼层由后续地图定位补充。已有地图数据可以继续用于可行区域与移动道具规划 |
| `stationary` | 需要至少 200 ms 的连续三维静止证据。离地运动、非零速度或不完整时间窗口不能确认为已停稳 |

2026-12-16 起，`support.max_walk_speed_cm_s` 与 `support.max_speed_cm_s` 是移动组件的两项原始限速。`support.gait` 依据本角色实测限速组合返回 `walk`、`run`、`sprint` 或 `null`。静止时也可以判断设置。依据与限制见[步态校准和采集结果](continuous-movement.md)。

普通角色移动没有已验证的体力门槛。兼容字段 `stamina`、独立游戏冲刺标志 `support.sprinting`、`control.can_sprint` 和未接入的路径进度均保留 `null`。需要验证飞天马时单独记录其自身条件。

### 可靠性

1. 同一次游戏请求读取原角色接口、当前玩家本体和移动组件。旧角色中心在一次跳跃中相对本体偏差最大 26.38 cm。仅在本机玩家归属成立，且独立脚底位置与本体脚底或本次实测碰撞体半高推得的脚底相差不超过 3 cm 时，才改用本体中心。没有固定角色高度常量。若两个中心明显分离且脚底不能互证，样本标记为无效。
2. 游戏时钟重复时不积累静止证据。重新绑定、关卡切换、时钟倒退、采样中断和位置突变均切断差分历史。流按单调时钟排期，慢读取跳过逾期采样，不积压请求。低于 7 Hz 时相邻间隔常超过 150 ms，宜用于单次读数，连续运动建议从 20 Hz 开始。
3. `ready` 表示关键观测齐全且新鲜，仍需逐项检查动作权限。`partial` 可以读取已有字段。例如光标可见时，无法仅靠关卡名和未屏蔽标志证明当前可自由操作。`invalid` 表示本次位姿无效，不复用旧坐标。`latest()` 默认拒绝超过 150 ms、无效或重复时钟的读数。`recent()` 是最多 256 条的诊断记录。

## 实机验收

[脱敏实测数据](live-motion-observations.json)包括只读采样统计和相对高度逐帧记录。动态验证由单独的后台输入脚本提供动作，采样器只读状态，验证没有使用图标或画面。

| 条件 | 结果 |
| --- | --- |
| 25 秒命令行流 | 500 条，20.01 Hz，读取耗时中位数 13.02 ms，95 分位 23.51 ms。光标可见，控制权限保留未知 |
| 2 秒正式 Aura 任务 | 成功返回 40 条，约 20 Hz |
| 原地跳 | 49 条，19 条离地且不能再次起跳，峰值高度 165.23 cm。接地变为假比首次明显升高早 81.5 ms，落地后跳跃许可恢复 |
| 前进、后退 | 各 65 条，沿镜头方向的峰值速度分别为 +431.45、−420.92 cm/s。往返后停稳，距起点 25.22 cm |

三段动态记录共 179 条，均取得直接速度。脚底交叉核对偏差在本轮记录精度内为 0。以上测试不能证明其他地图、载具、过场和各类菜单都能正确识别。更多边界见[数据契约和导航设计](../pre-design/movement-state.md)。
