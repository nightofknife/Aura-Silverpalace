# 后台角色移动与实机验收

2026-12-15，Windows PC 1.0.0.26，中文键鼠大世界，1280×720。游戏失焦、未最小化，保留原有 `pointer_006` 服务。客户端选择了**按住左 Shift 持续冲刺**。没有测试点击切换冲刺或手柄模式。

## 调用

本页描述单段移动。需要在同一段连续操作中改变方向、切换步态或记录同步训练数据时，请用[连续移动入口](continuous-movement.md)。

在有权访问本地桥接的 PowerShell 7.3+ 终端中运行。先选择开阔平地，每个示例都会单独执行一次。移动按当前镜头方向解释，坐标单位是厘米。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py cli.py run silver_city tasks:background_movement.yaml --inputs '{"forward":1,"right":-1,"duration_ms":420}'
& $py cli.py run silver_city tasks:background_movement.yaml --inputs '{"jump":true}'
& $py cli.py run silver_city tasks:background_movement.yaml --inputs '{"forward":1,"yaw":14,"duration_ms":800}'
& $py cli.py run silver_city tasks:background_movement.yaml --inputs '{"forward":1,"sprint":true,"jump":true,"jump_at_ms":830,"duration_ms":1230,"include_samples":true}'
& $py cli.py run silver_city tasks:background_movement.yaml --inputs '{"operation":"gait","gait":"walk"}'
& $py cli.py run silver_city tasks:background_movement.yaml --inputs '{"operation":"stop"}'
```

重复调用时可复用一个已打开的 `SilverCitySession`。下例选定奔跑步态，朝前跑动时右转 14°。每段结束都会等待实测坐标稳定。

```python
from plans.silver_city.src.services.movement_controller import Move

def run_and_turn(session):
    return session.move_character(
        Move(forward=1, duration_ms=800, gait="run", yaw=14), include_samples=True
    )
```

| 参数 | 行为 |
| --- | --- |
| `operation` | `move` 执行一段动作，`gait` 单独选择步态，`stop` 请求中止并核对停稳。空请求不会让角色前进 |
| `forward`、`right` | 均为 −1 到 1，正值表示前、右。向量长度超过 1 时等比例缩短。满幅八方向使用定向 WASD 消息，自定义方向与强度持续更新 `MOVE`。输入强度与实际速度没有固定比例 |
| `duration_ms` | 控制方向输入 50–5000 ms，默认 500 ms，冲刺默认 1500 ms。起步、惯性、跳跃和停稳检测都会影响整段用时。原地跳跃无需指定方向时长 |
| `gait` | `keep` 保持当前步态，`walk` 缓行，`run` 奔跑。2026-12-16 起，使用角色移动组件的两项速度上限，在两个不同游戏时刻确认当前设置，只在需要时按一次 Ctrl |
| `sprint` | 开启后先确认奔跑，整个方向输入期间按住左 Shift，到时先松左 Shift 再松方向键。按键释放可能发生在空中，停稳后再单独释放游戏内左 Shift 动作。全程不会补按 Shift |
| `jump`、`jump_at_ms` | 不传方向时原地跳，带方向时按指定偏移起跳。普通移动默认在 140 ms 起跳，冲刺默认在 950 ms 或结束前 85 ms 两者中较早的时刻起跳。偏移必须留出按键时间 |
| `yaw`、`pitch` | 移动中按相对角度转镜头，右、上为正。方向输入独立计时，镜头可能稍后才停稳。单独转向或面向 XY 时使用[后台镜头](camera-control-focus.md) |
| `restore_gait` | 默认停稳后恢复起始步态，跳跃也可能改变步态。若中途取消或丢失目标，优先释放已按的键，不再盲发 Ctrl |
| `auto_release_alt` | 复用镜头的大世界检查，默认允许在确认快捷栏展开且用户未按住实体 Alt 时向游戏窗口轻按一次 Alt |
| `include_samples` | 默认关闭。开启后回执包含 `trace`，可以交给[状态回放工具](../../tools/silver_motion_replay.py) |

## 回执与停止

在 `run.detail.final_result.user_data.movement` 查看结果。看 `verified` 确认任务目标，再看 `before`、`after`、`distance_xy_cm`、`relative_bearing`、`yaw_while_moving`、`jump_rise_cm`、`sprint_sustained_ms` 和 `stationary`。可选动作只在请求时要求相应证据。轨迹长为 `path_xy_cm`，起终点水平直线距离为 `distance_xy_cm`。停键后的位移按最接近释放时刻的采样估算，时间差在 `release_sample_offset_ms`。

控制器先确认静止，再开始一段动作。下表的时间和速度是本机验证过的初值，其他角色、帧率或版本需要复核。

| 检查 | 判据与异常 |
| --- | --- |
| 到时松开 | 独立线程按截止时间释放方向键和左 Shift。超过 400 ms 没有收到控制循环的检查信号也会尝试释放。自定义轴只清本次使用的移动层，不发全局 `CLEAR` |
| 取消与接管 | 窗口切到前台、HUD 消失、目标或服务变化、暂停、取消、姿态读取失败时中止。第二个会话调用 `stop_character()` 可通知正在执行的动作退出。随后检查实测静止。新起 CLI 有冷启动开销，紧急停止优先用已打开的会话或切回游戏 |
| 无进展 | 方向输入期间 850 ms 内水平进展不足 2 cm 会中止。方向或位移不符返回 `movement_not_observed`。这些信号不足以判定卡墙原因 |
| 跳跃 | 观察到脚底升高至少 30 cm 且从最高点回落至少 25 cm。只证明出现了升降轨迹，不能证明脚底已接触地面 |
| 冲刺 | 本次输入期间至少 3 个速度估计连续达到 580 cm/s，跨度至少 160 ms。没有持续加速返回 `movement_sprint_unconfirmed`，未请求却持续高速则返回 `movement_speed_unexpected`。短时间按键可能达不到阈值 |
| 停稳 | 释放后至少 200 ms、至少 4 次三维采样，间隔不大于 150 ms，各点距最后一点不超过 0.4 cm。起跳后额外避开早期静止和抛物线顶点。超过等待预算仍未停稳返回 `movement_not_settled` |

输入回执不明确时不重放动作。释放无法确认会报错。独立线程和停止信号需要本地进程正常运行，进程被强制终止或桥接完全断开时无法保证清理送达。重新连接先核对当前状态，避免重放旧动作。

## 验收记录

[测量数据](movement-observations.json)包含八方向、组合动作、独立停止与后续冲刺释放回归。[冲刺跳样本](movement-sprint-jump.json)保留了真实时间间隔和相对世界坐标，已把初始脚底位置平移到原点。

| 实测项目 | 结果 |
| --- | --- |
| 八方向各 420 ms | 全部实测成功。按起始镜头换算的水平偏角误差最大 2.197°，短按的净位移为 1.84–2.25 m |
| 非八方向 | 前进 0.55、向右 0.22，实测相对方向 23.28°，水平位移 2.44 m。反向也有实测位移 |
| Ctrl 步态 | 奔跑切缓行，移动后恢复奔跑。缓行 670 ms，含停止过程共移动 1.41 m |
| 持续按左 Shift | 等时 1.41 s 对照，普通跑 7.29 m，冲刺 9.39 m。通用 Shift 消息没有稳定触发加速，明确使用左 Shift 后生效 |
| 起跳 | 原地跳升高约 1.66 m，移动跳升高约 1.59 m。移动跳同时有约 2.90 m 水平位移 |
| 边跑边转 | 正式 CLI 请求右转 14°，实际在行进中转 14.13°，角色水平位移 3.73 m。反向复测 −14.08° |
| 跨会话停止 | 原计划输入 1680 ms，第二个会话发出停止通知，原调用在启动后 906 ms 报中止。确认停稳并再等 350 ms，位移 0 cm |
| 冲刺跳后返程 | 初测有一次只按 S 仍持续高速。增加停稳后释放游戏内左 Shift 的处理，以 830、670、910 ms 三种起跳偏移复测。三次冲刺和升降均确认，返程峰值 469–472 cm/s，未再出现持续高速 |

最后一组回归中，系统前台未切到游戏，游戏未捕获鼠标，角色距该组起点 7.69 cm，步态恢复为奔跑。这里只测了平地上的单段动作，精确停在指定坐标、分层跟路和设施通行仍需[移动状态与导航](../pre-design/movement-state.md)支持。
