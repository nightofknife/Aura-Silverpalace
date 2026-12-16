# Windows 1.0.0.28 移动数据核对

本目录包含离线模拟器、回放与验证代码。文中的 `dist/` 链接指向本地生成的页面，首次检出仓库时需先准备同版本的数值表并构建 FlatMotion。运行主世界模拟还需要导航与碰撞数据。详见[主世界构建和验证](../../../docs/research/pc-motion28.md#本机复现)。

## 可选高速镜头

[镜头与 W](../../../dist/silver_city/motion28-research/world.html#look) 提供 20 Hz 双轴指令编辑，支持即时和带延迟两种响应。[实测对照](../../../dist/silver_city/motion28-research/look-accuracy.html) 可按时间查看偏差。Python 通过 `from plans.silver_city.pc_motion.look import CommandEnv` 使用 0.3.1。默认 v2 满幅水平 120°/s、俯仰 64°/s，双轴各 201 档，步长 0.01。旧模型可用 `CommandEnv(profile="pc_look_rate.v1")`。重放原始决策时调用 `CommandEnv.from_header(header)`，20 Hz 的 v2、v1 和无倍率头分别为 8、4 和 1 倍。v2 的延迟沿用 v1 实测标定。详见[双轴镜头与输入单位](../../../docs/research/pc-motion-look.md)。

## 主世界与实测回放

本机重建了 21 个角色的数值曲线和 SP_OW_Main 步行面。打开[主世界移动实验室](../../../dist/silver_city/motion28-research/world.html)可选角色、步态、路线和动作模型。[实机与模拟器对照](../../../dist/silver_city/motion28-research/accuracy.html)可按轮次回放实测与预测，包括松键位置、滑行和停稳误差。

使用 `from plans.silver_city.pc_motion.markers import CommandEnv` 加载 0.2.3。每个决策用 `env.advance(command, dt)` 推进，`dt` 使用实测秒差。用 `snapshot()` 和 `restore()` 比较同一起点的候选动作。最新冻结版本在独立采集的 9 段换档与再起步测试中，松键及停点误差中位数分别为 8.56 cm、20.32 cm。试验使用 Munin 代理，动作种类和地形覆盖有限。详见[使用、数据来源、模型边界和复现方法](../../../docs/research/pc-motion28.md)。

## 原版平地模型与采集工具

本目录提供源代码。验证机可以先编译、采集或检查 CSV，再用同版本的本地数值表进行对比。生成报告后，在 `dist/silver_city/pc-validation/` 打开 `pc-curves.html` 查看动作曲线，打开 `index.html` 运行平地模拟。两个页面均可离线使用。

以下核对工具仍采用 V0.1 候选模型。参数表来自本机 WindowsClient，部分数值算法参考了另一份版本未确认的安卓库。新增的 PC 指令回放按约 20 Hz 决策采样，仍缺少客户端每个内部物理帧的输入和动作状态。核对版没有修改已发布的 V0.1，也没有将未验证的曲线或渲染滞后接入训练。

## 验证机从源码构建

在仓库根目录使用 Windows x64 和 Python 3.10 以上版本。以下命令编译本地动态库和网页使用的 WebAssembly 模块。不需要游戏进程、密钥或导出的数值表。

```powershell
python -m pip install ziglang==0.14.1
python -m plans.silver_city.motion.build --web
python -m plans.silver_city.pc_motion --help
```

产物为 `native/flat_motion/build/flat_motion.dll` 和 `flat_motion.wasm`。只采集数据时可直接跳到[实机记录](#实机记录)，无需编译。导入采集器不会启动游戏或加载运动库。

### 运行对照所需的本地文件

仓库不提交实机记录、游戏资源、密钥、编译产物和以下数值表。在两台机器间使用同一组已经导出的数据，保留下面的相对路径。不要覆盖验证机已有的完整导出。

```text
plans/silver_city/data/extracted/pc-1.0.0.28/
  motion/parsed/
    characters.json
    curves.json
    camera-assist.json
  pc-evidence/
    pc-motion-evidence.json
    pc-velocity-curves.json.gz
```

前三份表供 V0.1 训练接口使用。`compare` 和 `batch` 还需要 `pc-motion-evidence.json` 校验版本、角色与配置指纹。`report` 还要读取最后的向量曲线文件。已有单独的 V0.1 训练环境时，见[批量仿真和 Gymnasium](../motion/README.md#批量仿真和-gymnasium)。实机轨迹注意按输入实际生效的那一帧对齐。

已有完整本地 Windows 配置导出时，可以运行 `python plans/silver_city/reproduction/python/export_pc_motion_evidence.py` 重建后两份文件。该脚本读取 `motion/asset-index.csv`、对应的已导出文件和解析表、`pc-evidence/` 下的 `input-index.json`、`posture-index.json`、`velocity-index.json` 与其对应文件、`pc-settings.json` 和 `script-objects.txt`。它只解析现有导出，不会获取密钥或连接客户端。只有上述五份运行数据时可直接生成报告，跳过重建步骤。

```powershell
python -m plans.silver_city.pc_motion report
python -m pip install numpy gymnasium pytest
python -m pytest tests/test_pc_motion.py tests/test_flat_motion.py -q
```

可选的网页验证需要 Playwright 和 Chrome。安装 Python 依赖 `playwright` 后执行 `python -m plans.silver_city.pc_motion.verify_web`。缺少本地数据时，依赖这些数据的测试会跳过。

## 从 PC 配置确认的内容

| 文件 | 范围 | 阅读方法 |
|---|---|---|
| `pc-locomotion.csv` | 21 个角色，步行、跑步、冲刺共 63 行 | 速度上限单位为 cm/s，不能直接乘时间计算按键位移。945 个字段已重新核对原始配置和此前导出。 |
| `pc-schedules.csv` | 21 个角色的普通移动时序 | 时间单位为秒。空白代表未设置特定覆盖。 |
| `pc-transitions.csv` | 普通移动状态机的 20 条切换 | `!` 表示否定，`&` 连接条件。表中保留条件名，条件内部逻辑待验证。 |
| `pc-velocity-clips.csv` | 441 个动作分支，包括 21 个没有直接曲线的通用 RunStop 条目 | 420 个分支有平移曲线。动作时长、变换时点及曲线终点各自独立。 |
| `pc-curves.html` | 632 条向量曲线，共 151,192 个线性关键点 | 可选角色、分支和通道，并导出两角色的原始数据点。曲线用原始单位展示。 |
| `pc-camera.csv` | 21 角色 × 8 个镜头配置，共 168 行 | 俯仰按度，长度按配置原值。移动端覆盖字段来自 PC 包中的跨平台配置。 |
| `pc-checks.json` | 配置计数、输入和镜头字段、模型数据指纹 | `validated_against_measured_pc_frames` 当前为 false。 |
| `simulated-baseline.csv` | 21 角色 × 30、60、120 Hz | 全部为模型输出，包含 W 一秒、两秒、松键和 D 十二秒测试。 |
| `simulated-frame-pacing.csv` | 21 角色，三种帧间隔排列，平均均为每秒 60 次更新 | 用相同总时长和帧数比较输入响应，只改变帧间隔顺序。 |
| `sensitivity-only.csv` | 90°/s 匀速转动一秒，比较三种假设插值 | 只展示对参数的敏感性，无法证明客户端使用了哪种插值。 |

### 会影响后续训练的差异

- 角色配置通过 `PDA → CDA_PostureCtrl → DA_Motions` 指向角色动作，普通移动姿态状态机为 `DA_PSM_N_Velocity_Hero`。待机后有进入 Start 和直接进入 Moving 两条分支，由 HasMovementInput 与 IsIgnoreStart 等条件控制。不能把每次 W 当作必经起步。
- Munin、Firtho、Susan 的奔跑上限都为 450 cm/s，RunStart 的 OverrideDuration 分别约为 0.983、1.100、1.367 秒。它们是动作时长。RunStopLU、RunStopRU 还会引用不同的时序与曲线。实际滑行距离、速度和朝向要靠真实坐标对齐验证。
- 普通移动的 TimeForRun 为 0.20 秒，InputPersistTime 为 0.10 秒，GaitPendingDuration 为 0.05 秒，SprintStartMinDuration 为 0.50 秒。手柄 Run → Walk 有 0.25 秒的独立覆盖，键盘该列表为空。左 Ctrl 为 PressToggle，左 Shift 为 HoldLatch，HoldToLatchTime 和 SprintHoldNeedTime 约为 1.17 秒。这个值不能当成冲刺起步延迟。页面模拟左 Ctrl 切换步行，仅用 Shift 按住模拟冲刺。
- `CDA_CameraProxy → CameraEntryPointData → EP_EXPLORE_VELOCITY_STATE` 是默认运行的普通探索镜头配置。21 个角色的默认视场角为 90°，弹簧臂长为 220，俯仰区间为 −60° 至 +35°。中景、室内和速度混合端点也为 −60° 至 +35°。近景、观察为 −50° 至 +20°，两种侧身状态为 −45° 至 +50°。普通按 D 不一定切换到侧身状态。
- 旋转滞后已启用，RotLagSpeed 默认 30，bOverrideRotLagSpeedMobile 为真，RotLagSpeedMobile 为 50。这些是镜头参数，不能解释成帧率、精度倍率或镜头闲置计时。具体游戏是否使用该分支需要运行时数据。普通移动自动回正的闲置阈值为 8 秒，冲刺为 2 秒，另受输入阈值和状态初始化控制。
- `EP_EXPLORE_SPEED_MODIFY` 的混合曲线有两组，起点都是 (0, 约 0.0000000312)。20 位角色的其余关键点为 (150, 0)、(450, 0.3)、(650, 1)，Morgane 的其余关键点为 (250, 0)、(600, 0.3)、(900, 1)。当前页面只按手选状态应用俯仰限位，不自动切换配置或叠加推测的滞后。
- 该版本默认引擎设置 bUseFixedFrameRate 为 False。不能从本机 60 FPS 上限、镜头 LagSubSteppingSize 或 AsyncTraceInterval 推定物理时间步。回放按记录的相邻时间戳推进。
- 常规角色的 CommonMove 与默认网格配置未显式写出玩家胶囊尺寸覆盖。V0.1 中的半径 42 cm、半高 96 cm 仍是候选默认值。角色身高和角色原点离脚的距离不能独立确定碰撞半径。平地核对版没有碰撞。

## 实机记录

`plans/silver_city/pc_motion/capture.py` 只使用 Python 标准库。它接收现有采集程序已经得到的值，不会打开游戏、发送按键、访问进程或连接网络。以下片段放入已有记录循环，变量由调用方提供。采集文件采用独占创建模式，每个动作使用新文件名。

```python
from plans.silver_city.pc_motion.capture import PCRecorder

with PCRecorder(
    "captures/Munin-W2-01.csv", build="1.0.0.28", character="Munin", view="explore", source="pc"
) as writer:
    for frame in existing_record_stream:
        writer.record(
            frame.index,
            frame.seconds,
            pose=frame.pose,
            keys=frame.movement_keys,
            action=frame.applied_action,
            focused=frame.focused,
        )
```

| 内容 | 约定 |
|---|---|
| 帧、时间 | 第一条为动作前的初始位姿，此后每条记录本次更新采用的输入和更新后的位姿。时间用单调递增的秒，第一条自动归零。帧号尽量取实际更新序号。仅有采样序号时无法证明客户端没有漏帧。 |
| pose | 需要 x、y、z、character_yaw、camera_yaw、camera_pitch。坐标为 cm，角度为度。也可提供 character_location、character_rotation、camera_rotation 字典。向量数组依次为 X、Y、Z，旋转数组依次为 Pitch、Yaw、Roll。 |
| 可选观测 | control_rotation 或 control_yaw、control_pitch 用于区分控制朝向和渲染镜头。vx、vy 要成对提供。还可记录 feet_location、feet_z、yaw_idle、fov、zoom。缺失的初始速度和空闲时间以 0 初始化，报告列出默认项。 |
| keys | 当前区间内按下的移动键集合，例如 `{"W", "Shift"}`。只支持 W、A、S、D、Shift、Ctrl。已知无按键传空集合，未知可省略。 |
| action | 可省略或传 None。若可取得完整输入，提供 forward、right、gait、camera_dx、camera_dy、look_activity 字典。方向分量在 [−1, 1]，步态为 Walk、Run 或 Sprint。镜头增量是该帧实际发出的角度指令，look_activity 为输入活动幅值。不要从结果反推输入，也不要把鼠标原始计数直接填入角度。 |
| 来源 | source 仅在有真实 PC 记录时使用 pc。模型输出使用 simulation，测试数据使用 fixture。每个文件保持同一角色、镜头状态、版本和来源。 |
| 视图 | explore 普通探索、speed 速度混合端点、indoor 室内、mid 中景、close 近景、observe 观察、strafe 或 strafe2 侧身。 |

已有 CSV 可参考 `capture.py` 中的 `FIELDS` 或报告目录中的 `columns.csv`。有按键和完整位姿时也能统计位移，缺少完整动作时报告标记 pose_only。批量回放需要 Windows x64 和 Python 3.10 以上，在仓库根目录执行。

```powershell
python -m plans.silver_city.pc_motion batch captures --out pc-comparisons
python -m plans.silver_city.pc_motion compare captures/Munin-W2-01.csv
```

批量结果为 `summary.csv` 与 `status.json`。每条记录有单独的 `report.json`。输入完整且片段符合平地模型条件时，另有 `predicted.csv` 和 `residuals.csv`，后者有逐帧水平位置偏差和角度误差。只使用首帧初始化，后续真实坐标不参与模型推进。paired_pc_candidate 仅表示文件声明为 PC、版本及基础检查通过，无法自动验证数据出处或模型精度。若输入目录为空，状态为 no_paired_pc_data。

### 时间步敏感性

下表是 V0.1 运动模型对 Munin 的预测。W 持续 2 秒，在 1 秒截取中间位置，松开后再观察 0.5 秒。D 用独立的 12 秒片段，记录第一次非零水平回正的时间。

| 每帧时长 ms | W 1 秒 cm | W 2 秒 cm | 松键后 cm | D 首次回正 s |
|---|---:|---:|---:|---:|
| 33.33 | 407.79 | 857.79 | 3.58 | 8.067 |
| 16.67 | 404.27 | 854.27 | 6.23 | 8.017 |
| 8.33 | 402.42 | 852.42 | 9.12 | 8.042 |
| 8.33 / 25 交替 | 405.03 | 855.03 | 5.44 | 8.033 |
| 25 / 8.33 交替 | 405.23 | 855.23 | 3.94 | 8.025 |

平均每秒 60 次更新的三组测试分别使用固定 16.67 ms 和两种交替序列。结果表明平均帧率不足以还原该模型的位移与制动。因此应保留每帧时间戳。此实验尚不能判断 PC 游戏和安卓游戏之间的差异或精度。

### 第一轮实机核对

1. 先选能使用的角色，在无碰撞、地势平整、镜头状态固定的区域记录。每段保留起步前的静止帧与松键后的完整停步过程。先试 W 1 秒、W 2 秒、W 持续 3 秒后松键，再试 W 转 S、W+D。以实际记录到的按键持续时间为准。
2. 同一角色改变松键时间，以区分左右脚分支。不同角色优先比较奔跑上限相同、起步时长不同的一组。缺少角色时无需为此获取新角色。
3. 镜头先有一次明确的人工输入，再只按 D 约 12 秒，观察闲置回正。另做一次不移动的匀速转镜头与停转，能记录时同时保存控制朝向和渲染朝向。后者用于区分输入、自动回正和滞后。转向误差按最短角距离计算。
4. 可分别在不同帧率上重复，连续记录真实时间。按键起点取第一条有效输入前的位姿，位移按 1 秒和 2 秒时间点插值。动作中途改变方向时停止该段统计。松键后连续三段速度不超过 1 cm/s 才报告停稳时间，时间记到第一段末。无镜头输入时偏航累计相对起始朝向达到 0.1° 的首时刻仅作诊断。
5. 丢帧、失焦、时间间隔异常、离开平地或超出当前俯仰范围会在报告中单列。不同版本、模拟数据和样例不进入配对 PC 候选集。若没有可核实的客户端输入与位姿，不应把模型回放结果当作真实训练标签。
