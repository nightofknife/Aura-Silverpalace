# PC 角色连续跟随与动作网络

2026-12-17 更新。本文保留八方向网络和历史对照。现在 `session.follow_ground_path(path)` 默认使用 [W 前进与双轴转镜网络](pc-forward-policy.md)，启用长直段疾跑，默认时限 60 秒。下文的 `GroundActor` 仍可作为显式策略传入。新旧转镜标定不同，历史时序和权重需配套使用。

2026-12-16，Windows PC 1.0.0.28，后台键鼠，按住左 Shift 冲刺。实测为同一角色在主城平地、游戏失焦但未最小化的结果。角色 ID 在日志里缺失，离线用限速吻合的 Munin 参数作近似。

**到达按脚底 XYZ 判定，允许带速经过。** 14 次实机跟随一共记录到 44 次按序进入，全部通过，中间停步 0 次。最后一个目标的首次命中误差中位数 21.31 cm，最大 34.30 cm。全部 14 次在松键后都滑出了 35 cm，所以后续需要站定交互的任务必须另查停点。[实测与训练记录](pc-path-following-observations.json)包含各次回执、模型指纹和模拟器验收结果。

## 旧版八方向策略的接入方式

- [GroundPath](../../plans/silver_city/src/services/ground_path.py) 接收绝对脚底世界坐标，按顺序提供 1–2,048 个 XYZ，单位 cm。中间点默认 XY 60 cm，最后一点 35 cm，高差容差 20 cm。仅支持已经核实连通、净空充足的同层地面。默认离开当前线段 120 cm 中止。此距离只限制偏离，不能证明角色周围有相应净空。
- [GroundPathFollower](../../plans/silver_city/src/services/path_follower.py) 在游戏的每个新鲜样本上更新通过记录。可以在进入目标范围的同一帧用 `on_arrival` 接入新路线，也可以在本次决策前调用 `retarget` 改道。路线版本必须严格递增，更新不会清空速度历史或强制松键。另有独立递增的局部命令版本。
- [GroundActor](../../plans/silver_city/src/services/ground_actor.py) 是默认动作策略。用户可传自己的 `policy(observation) -> Drive | None`。返回 `Drive()` 表示释放方向、保持控制会话，返回 `None` 表示结束本次控制。默认策略在最后目标已命中且没有后续路线时返回 `None`。自定义策略也可在 `arrived` 后继续给动作，仍受当前走廊和安全检查约束。
- [持续输入控制器](continuous-movement.md) 负责保留已按住的方向键、切换输入、确认实际步态和超时释放。切回前台、按 Esc、失控、过期或丢失接地时终止。控制回调内不要做规划、读文件或等待模型服务。正常结束后驱动层会等角色滑行完、恢复原来的跑走设置并复读位置。

### Python 调用

已有桥接会话、已核实的同层路线和一个预先计算好的下一段时，可以这样交接。输入数组均为脚底 XYZ，不能拿胶囊中心代替。

```python
from plans.silver_city.src.services.ground_actor import GroundActor
from plans.silver_city.src.services.ground_path import GroundPath

def follow_pair(session, first_xyz, second_xyz):
    first = GroundPath(first_xyz, revision=1)
    second = GroundPath(second_xyz, revision=2)
    actor = GroundActor()

    def next_path(obs):
        return second if obs.revision == 1 else None

    return session.follow_ground_path(
        first, policy=actor, on_arrival=next_path,
        steer_camera=True, allow_sprint=False, timeout_ms=30000,
    )
```

`obs.entered` 是本帧新发生的通过事件，`obs.arrived` 在当前版本首次命中最后目标后持续为真。交接时旧目标的事件交给 `on_arrival`，动作策略在同一个采样序号收到新目标。主控线程也可构造跟随器后，在 `session.drive_character` 的回调里先取异步规划结果并调用 `follower.retarget(path)`，再返回 `follower(state, elapsed_ms)`。重复和过期版本返回 `False`。不要因同一路线的走廊裁剪每帧重置路径。

### Aura 任务

[follow_ground_path.yaml](../../plans/silver_city/tasks/follow_ground_path.yaml) 默认使用[连续跟线策略](pc-forward-policy.md)。以下示例显式关闭镜头控制，用于复核本文的八方向策略。将本机已复核的同层路点保存为 JSON 数组。文件应只包含三元数组，坐标不可直接沿用录像中的起点。

```powershell
$points = Get-Content -LiteralPath .\verified-points.json -Raw -Encoding UTF8 | ConvertFrom-Json -NoEnumerate
$payload = @{points_cm=$points; steer_camera=$false; allow_sprint=$false; timeout_ms=30000} | ConvertTo-Json -Depth 6 -Compress
& .\.venv\Scripts\python.exe cli.py run silver_city tasks:follow_ground_path.yaml --inputs $payload --timeout-sec 55
```

结果在 `run.detail.final_result.user_data.follow`。任务运行成功只说明控制过程结束。

| 字段 | 含义 |
|---|---|
| `path_ok` | 最新路线中每一个点都在控制采样中按序命中。仅用真实读到的脚底位置，未做两帧之间的穿越插值。 |
| `passed` | 全部路线版本的命中事件，含版本、点号、是否最后一点、采样序号、控制经过毫秒、实测位置、误差、速度和步态。 |
| `position_ok` | 最终回读时确实静止且仍在最新目标范围内。即使回读停点刚好在圈内，也不会补记之前跳过的路点。 |
| `error_xy_cm`、`error_z_cm` | 停稳后的误差。通过瞬间的误差读对应的 `passed` 项。 |
| `peak_deviation_cm`、`interior_stops` | 主动控制期间对当前有限线段的最大偏离、运动开始后的中间静止事件数。释放后的滑行另计。 |
| `released`、`stationary`、`system_input` | 是否已释放、实际停稳、是否占用系统输入。本批分别为真、真、假。 |

导航对接用 `GroundPath.from_navigation(route, map_version=client_version, mesh_revision=active_mesh_hash)`。版本和网格指纹来自独立核对过的运行环境。适配器只取完整、单段 `walk` 路线，检查主世界、终点、接地约束、版本、网格与高度。它只导入路径几何。上游声明 `arrival=settled` 时仍需同时确认 `path_ok`、`position_ok` 和任务所需的交互条件。紧贴边缘的折线须另核净空。特殊连接、动态障碍、跨层、缺失区域和自动重规划均不在这次实机范围。

## 网络输入与动作

[动作模型](../../plans/silver_city/data/motion/actor_v1.npz) 的 SHA-256 前缀为 `987aaa7e9a6e`，28,802 字节。每次决策仅需 NumPy，模型是 26 → 64 → 64 → 20 的全连接网络，隐藏层为 ReLU。[旧模型](neural-movement.md) 预测给定动作后的位移、速度和滑行，仍用于原来的短程任务。

| 输入组 | 特征 |
|---|---|
| 目标与路线 | 镜头坐标系下到当前点的单位方向和距离、通过半径、下一段方向及长度、前方连续直线长度、计划转角的余弦和正弦 |
| 身体与速度 | 身体相对镜头的朝向、当前前向和横向速度、换算到同一镜头坐标系的上一帧速度 |
| 实际输入与步态 | 上一帧持有的方向、Shift、实际走跑冲刺档、输入与档位各自持续时间 |
| 允许的动作 | 能否转镜、是否允许冲刺 |

特征顺序见 `ground_actor.FEATURES`，训练和实机共用 `encode`。输出前 9 项选空档与八个键盘方向，接下来 3 项选步行、奔跑、冲刺，最后 8 项给各个非空方向的水平转镜量。解码器只取当前获选方向的转镜量并限制在 [-1, 1]。禁止冲刺、禁止转镜时屏蔽相应动作。到达、高度、路线版本、停机和释放由独立逻辑处理。

## 为什么方向轴偏慢

同起点、同角色、同方向对照，速度取首次输入后 0.65–1.85 秒内第一帧到最后一帧的脚底水平位移除以实测时间差。以下单次数字对应录像，不代表上限。

| 操作 | 水平速度 | 方向或输入直读 |
|---|---:|---|
| 持续按住 W | 4.53 m/s | 初始帧之后的 38 次观测均有输入 |
| 约 50 ms 按下、50 ms 松开 W | 2.26 m/s | 19/38 次有输入 |
| 每秒约 20 次满幅正前方 MOVE | 2.38 m/s | 常规控制采样点 0/38 次有输入 |
| 方向轴右偏 12° | 2.38 m/s | 实测右偏 14.14° |
| W 叠加右偏 12° 方向轴 | 4.51 m/s | 实测 -0.07° |
| 镜头先右转 12°，持续按 W | 4.53 m/s | 实测右偏 12.06° |

另一次错开采样的对照隔四个新鲜观测发送一次满幅轴输入，中间不发零值。18 次发送中，回执后第一帧有 14 次读到非零输入，第二帧起全部归零，前两帧延迟中位数约为 9.7 和 41.3 ms。由此可以解释常规采样为什么会错过方向轴。没有测出确切引擎帧数，也没有证据表明轴命令在内部真的生成 W 点按。另 30 次前后向试验中，持键与轴输入投影速度中位数分别为 450 和 243 cm/s，提高请求频率至实际约 59 次/秒仍未追平持键。

## 实机与模拟器

最初强制检查停点的控制方案在 10 条路线中有 5 条停在目标半径内。后续在 24 段直线校准中，先释放方向再等走路档生效的 6 次平均停点误差约 7.5 cm。用户将本次目标明确为持续控制和经过判定后，取消了跟随器中的终点刹停策略。两个口径不能合并统计。

现行动作网络通过 13 条实机路线和一次正式 Aura 任务。实机闭环中三目标接力只发了一对 W 按下与松开，双掉头用时 4.77 秒，短折返主动切换步行，冲刺前两个路点约 701 cm/s。14 次最终目标首次命中误差 12.91–34.30 cm，最大路径偏离 90.35 cm，释放后停点偏差 71.33–176.39 cm。该组路线单独用于控制器测试，未并入下列模拟器盲验。0.2.1 对这 14 次按原输入开环重放，松键位置误差中位 17.64 cm，短折返最大 246.39 cm，仍需实机状态反馈。

每次盲验先固定代码哈希和动作清单，再采同场地数据。每一段只用第一帧播种，重放真实决策和时间间隔，保持模拟器历史直到松键后 3.5 秒。松键位置取最后有效主动采样，稍早于实际释放消息。滑行误差比较两个位移向量，停点误差直接比较最后位置。按样本计算中位数和最近秩 P95。此处 35 cm 只衡量两条轨迹是否接近，与控制器目标是否命中无关。

| 新实机集 | 版本 | 完整 | 松键误差中位 / P95 | 滑行误差中位 | 停点误差中位 / P95 | 停点误差 ≤35 cm |
|---|---|---:|---:|---:|---:|---:|
| 第一轮 | 0.2.0 | 34/36 | 10.98 / 71.28 cm | 19.85 cm | 31.05 / 102.23 cm | 18/34 |
| 第二轮 | 0.2.0 | 40/40 | 10.49 / 85.84 cm | 37.90 cm | 51.90 / 136.34 cm | 14/40 |
| 第二轮 | 0.2.1 | 40/40 | 10.35 / 19.14 cm | 5.57 cm | 12.62 / 44.43 cm | 35/40 |
| 第三轮 | 0.2.1 | 30/30 | 13.43 / 54.86 cm | 19.42 cm | 24.28 / 102.51 cm | 16/30 |
| 第三轮 | 0.2.2 | 30/30 | 6.31 / 243.19 cm | 7.97 cm | 11.39 / 445.31 cm | 22/30 |

第一轮两次 W 换 S 后请求 Ctrl 未确认，已松键并单列。第一轮揭盲后可用于 0.2.1 校准，所以只在第二轮同批比较两个版本。新版本在 6 次助跑后冲刺中把松键误差中位从 79.75 降至 12.08 cm。最大两个例外出现在松开 W 约 100–150 ms 后立即重新按下，停点误差达 87.37 和 148.89 cm。后续补了 8 次不同松键间隔和 6 次变向、换挡对照作为校准集。

第三轮核对了 157 条已知记录的版本和哈希，再采集 30 条新输入。0.2.2 的 8 段短暂停步再起跑，松键误差中位从 23.83 降至 3.85 cm。但 `gear_0`、`gear_1` 都出现身体朝前、模拟位移仍往后的现象，停点误差分别为 445.31 和 535.00 cm。第三轮没有排除无手动转镜但镜头自身偏转的记录。对最大偏航超过 1° 的这类样本，报告额外标注 `camera_drift`。

## 离线训练与复核

本机从 PC 1.0.0.28 重建的导航网格有 313,870 个面，`coverage_complete=false`。从中抽取同层短路线，按 100 米地理格分割训练和评估，所有端点都落在同一个格子里。6,034 条训练路线产生 355,099 个可用于学习的决策帧。用保留动作历史的模拟器比较 22,582 组 0.2 秒短期动作，采用 1,902 个代价更低的替代方向。训练混合 196,608 个合成示范与模拟决策，共 551,707 个样本。实机记录用于诊断、模拟器校准和独立验收，没有直接充当网络动作标签。

每条轨迹按 60 Hz 物理步长生成，再在 Detour 上逐帧检查。碰到边界、离开同层或超出走廊都计为失败，训练也截去接触附近及以后的帧。预测动作的短时分支本身只考虑平地响应，不能代替碰撞检查。表中分位数只统计通过且没有碰撞的路线，评估集为同一批 1,466 条。

| 模拟版本 | 初始模型 | 加入地图数据后 | 新模型碰边 / 偏离 | 成功路线最大偏离的 P95 |
|---|---:|---:|---:|---:|
| 0.2.0 | 1,412 | 1,419 | 46 / 1 | 82.51 → 85.77 cm |
| 0.2.1 | 1,410 | 1,418 | 46 / 2 | 82.61 → 86.43 cm |

批量训练提高了这批路线的通过数，少量路线偏差仍大。可行走网格上的直线连通不能保证带速转向有足够空间。没有把整张地图标记为实机可通行。

随后用 0.2.1 和当前网络重采同一批训练路线，得到 356,009 个决策帧。比较 22,147 组候选动作，替换其中 1,814 组，得到候选权重 `0eaafe524324`。它在原评估集上通过 1,420 条，比现用权重多 2 条。再以种子 281217 单独抽取 14,000 条，限评估地理格，剔除首批已使用的中心面，剩余 2,417 条。两者均通过 2,282 条，只有现用权重通过 28 条，只有候选通过 16 条，均未通过 91 条。现用权重合计 2,310 条，候选 2,298 条。因此保留已经通过实机验收的 `987aaa7e9a6e`，候选只保存在本地实验目录。

复跑需要本机[模拟器和 PC 导出数据](pc-motion28.md)、Node 导航依赖，以及训练机器上的 PyTorch。下面把产物放在独立实验目录中。首批训练采集用 0.2.0-rc1，后续可用 `command` 对照 0.2.0 或 `cadence` 运行 0.2.1。模拟器口径变化会影响结果。

```powershell
$py = ".\.venv\Scripts\python.exe"
$dir = "dist/silver_city/pc-actor-study"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
node tools/sample_silver_routes.mjs sample "$dir/routes.json" 7500
& $py tools/train_silver_actor.py --output "$dir/initial.npz"
& $py tools/rollout_silver_actor.py "$dir/routes.json" "$dir/initial.npz" train "$dir/train" --backend command
& $py tools/train_silver_actor.py --rollouts "$dir/train/examples.npz" --output "$dir/policy.npz"
& $py tools/rollout_silver_actor.py "$dir/routes.json" "$dir/policy.npz" evaluation "$dir/check" --backend cadence
```

本地实机记录保存在 `logs/silver_city/drive/<episode>.jsonl`。原始录像、世界坐标和模型对照页面在本机保留。重放时先核验索引内的 SHA-256，未完成的记录单列。`--backend command`、`cadence` 和 `continuity` 分别表示 0.2.0、0.2.1、0.2.2，可以在同批输入上互换。

```powershell
$dir = "dist/silver_city/pc-follow-20261216"
& .\.venv\Scripts\python.exe tools/evaluate_silver_actor.py "$dir/audit-v021-inputs.json" "$dir/replay.json" --backend cadence
& .\.venv\Scripts\python.exe tools/evaluate_silver_actor.py "$dir/audit-v022-inputs.json" "$dir/replay-pair.json" --backend continuity --compare cadence --freeze dist/silver_city/motion28-research/freeze-v022.json
```

`--freeze` 核对源码、模型与曲线指纹、校准清单和输入条件。校准集与新验收集按记录 ID 和 SHA-256 双重去重。复测环境还需保留冻结文件中列出的校准索引。

- `pc-input-comparison.mp4` 给出输入方式的实机对照，含原速和慢放。
- `pc-route-follow.mp4` 给出七段带同步按键、步态和轨迹的实机录像。
- `pc-sim-compare.html` 可直接离线打开。按动作或误差排序，拖动时间轴查看同一时刻的游戏和模拟器读数。
