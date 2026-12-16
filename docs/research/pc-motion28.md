# 白银之城 PC 1.0.0.28 移动模拟与主世界实验

[镜头与 W 的双轴实验](pc-motion-look.md) 默认使用 `pc-look-0.3.1`，水平 120°/s、俯仰 64°/s，每轴 201 档。v1 和无倍率头的历史记录仍用 0.3.0 的输入倍率。普通路线模型和历史验收保留原始输入单位。

仓库提供模拟器源码、页面模板、验证程序和测试。文中的 `dist/` 链接指向本地构建结果。首次使用请先看[运行环境和数据要求](../../plans/silver_city/pc_motion/README.md)及[本机复现](#本机复现)。

2026-12-16，Windows x64，当前实机验收为小样本。页面默认使用 `pc-command-0.2.3`。原版 FlatMotion、独立动作模型、0.2.0 至 0.2.3 四个指令版本均能切换。所有命令从仓库根目录运行，仿真和回放完全离线。实验没有向游戏发送输入，也没有改动实机控制器。

## 从哪里开始

1. 用 Edge 或 Chrome 打开[主世界移动实验室](../../dist/silver_city/motion28-research/world.html)。选「动作演示 · 转身折返」，点跟随、播放和逐帧按钮，观察起步、转向、转身和制动。动画用独立制作的人形示意。
2. 从「街区穿行」「同 XY 换层」「跨城长线」和「孤岛检查」开始。也可以点起点或终点后在地图选面，或输入脚底 XYZ 厘米。左键平移，右键旋转，滚轮缩放。支持俯视、跟随和隐藏上层。点击「模拟路线」执行离线试算。
3. 手动模式中直接在步态菜单换档。WASD 移动，Q / E 转镜，Shift 冲刺，Esc 结束。步行时按住 Shift 会把基础档位设回跑步，松开后回到普通跑。该规则在离线输入层生效。网页不模拟 Ctrl 切换，也不连接游戏的行走模式接口。
4. 打开[实测对照](../../dist/silver_city/motion28-research/accuracy.html)，选择一轮和一条记录。点「松键」和「停稳」对照误差，再点「在主世界查看本段」。地图的「实机与模拟轨迹对照」也可直接选记录。橙色折线是实测，绿色轨迹是模型从首帧开始的预测。橙色位置标记在相邻实测样本间插值，仅用于显示。实测停止采集后保持最后一个停点。该模式不吸附导航面。
5. 路线 CSV 标记为 `simulation`，含模型、地图指纹、预测状态、每帧输入与初始镜头空闲时长。回放对照 CSV 标记为 `comparison`，包含仿真帧与标明插值的实测位置。回放的统计误差取真实采样时刻的数值。
6. [数值曲线](../../dist/silver_city/motion28-research/reference/pc-curves.html) 可查角色、动作分支与通道。[版本核对页](../../dist/silver_city/motion28-research/reference/index.html) 保留原版物理模型。该目录下的 pc-checks.json 中 posture_curves_applied=false 仅描述原版核对页。主世界的 PC 指令模型已使用姿态曲线。

## 数据来源

[本地包核验](../../dist/silver_city/package-check-1216/核验说明.md) 确认清单的 788 组都有密钥映射。已装 752 组、2,208 个文件通过核验，包含本次增量的 13 组。未装的 36 组为历史外语语音和 DLC，未做实物验证。报告、页面和源码均不包含密钥。

从本机安装包按版本、补丁顺序合并，核对删除标记与解压后的块哈希。DT_AllCharacter 的英雄 ID 取 1000 至 1999，不使用替身与实验体。角色沿表内 InstancePawnData 和组件引用解析，例如 Rex 指向 PDA_RexHero。保留 836 份本地数值来源，包括角色总表。导出器实际引用 835 份，逐文件校验 SHA-256。角色普通三档的 945 个字段验证通过。便携版与完整表的物理配置指纹相同。

| 数据 | 本次提取 |
|---|---:|
| 角色、步态行、镜头配置 | 21、63、168 |
| 普通移动状态切换 | 20 |
| 动作分支 | 441，其中 420 份有平移曲线 |
| 向量曲线、线性关键点 | 632、151,192 |

[完整数值来源](../../plans/silver_city/data/extracted/verified-motion/pc-1.0.0.28/) 与便携版精简参数分开保存。运行所需的 pc-motion-evidence.json 及 pc-velocity-curves.json.gz 在 [PC 版本目录](../../plans/silver_city/data/extracted/pc-1.0.0.28/pc-evidence/)。仅有 Git 源码或便携版时无法凭空重建这些本地数据。原版 DLL 在本机曾报非法指令，当前本地库为 MSVC x64 同源构建。

## 模拟层与边界

- `MotionEnv` 是原版平面物理。新版从相同的速度、镜头、角度和时间约定出发。输入向前和向右，角度单位为度，世界长度为厘米。
- [PostureEnv](../../plans/silver_city/pc_motion/posture.py) 根据初始朝向与方向选前进、90° 或 180° 起步，普通转弯复用角色转速。大角度反向使用 Pivot。松键选取 WalkStopLU/RU、RunStopLU/RU 或 SprintStop。采样曲线按向前 Y、向右 −X 的局部约定旋转至世界，Z 方向旋转曲线解释为转向进度。剪辑的调度时间和最后一个关键点时间并不总相同。
- [0.2.0 CommandEnv](../../plans/silver_city/pc_motion/command.py) 单独处理档位请求、起步后方向中断、转身期间档位切换和停止曲线的进入时间。Ctrl 是否被客户端实际接受无法从请求确定。用 `advance(command, dt)` 处理一次 20 Hz 决策，dt 用相邻决策的实际秒差。水平镜头输入按每决策 0.75 度乘归一化 look_yaw。直接用 `step` 时 camera_dx 为这段的总度数，不要重复乘。该模型不支持跳跃或主动俯仰指令。
- [0.2.1](../../plans/silver_city/pc_motion/cadence.py) 依据跑步同步标记和停止曲线选择制动起点。持续奔跑后请求冲刺和静止起冲使用不同等待时间。
- [0.2.2](../../plans/silver_city/pc_motion/continuity.py) 在短暂松键后重新进入起步曲线，按前一采样点的朝向解释位移，保留被打断的转身进度。步行中多次反打会使这个版本的身体朝向和移速方向分离，已保留对应失败记录。
- [0.2.3](../../plans/silver_city/pc_motion/markers.py) 用上一档位的步相选择步行转身分支。切回跑步后，老动作仍可限制速度，触发条件满足后才能换向加速。松键时在动作固有的 60 Hz 时钟上选择停止曲线。主要校准针对 Munin 键盘输入。参数是从数值曲线和实测拟合的近似，无法保证任意起点的隐含步相正确。
- 角色身份未写入实测日志。Munin 的 150 / 450 / 701.003 cm/s 限速与本机实测吻合，仍按代理角色标记。其余角色只做过参数和计算一致性检查。自定义轴使用 PC 1.0.0.26 训练分区的巡航中位值，单独建模，不能与实体键混用。动作选择、左右脚相位、切档等待和转向门槛均含实测近似。可见人形为独立制作的关节示意，根位置和朝向来自模拟，四肢步相由程序生成。没有复刻角色骨骼、蒙皮或原始动画。
- [浏览器运动实现](../../plans/silver_city/map-viewer/scripts/posture-actor.mjs) 与 Python 读取相同导出。分别核对所有 21 个角色的起步、转身、刹车、步态切换和相机，另测代理角色自定义轴。406,399 个无障碍仿真帧的最大 XY 差小于 0.000001 cm。这只证明两套实现一致。

## 接入本地引擎

每个被模拟的角色使用一个独立环境。只在初始化或丢失跟踪后重新播种。对于同一状态的多条候选路径，先保存快照，分别恢复该快照再推进，保留脚相、转身进度和待处理的步态请求。快照只能在相同模型版本和参数下恢复。

~~~python
from plans.silver_city.pc_motion.markers import CommandEnv

env = CommandEnv("Munin", hz=60)
env.reset(position=(0, 0, 0), camera_yaw=0, character_yaw=170)
for _ in range(26):
    env.advance({"forward": 1, "gait": "run"}, .05)
seed = env.snapshot()
turn = env.advance({"forward": -1, "gait": "run"}, .05, record=True)
print(turn[-1].clip, turn[-1].position)
env.restore(seed)
print(env.wait(3.5, gait="Run").position)

from plans.silver_city.pc_motion.sensitivity import release_window

env.restore(seed)
for option in release_window(env, {"forward": 1, "gait": "run"}, .05):
    print(option.frames, option.coast_cm, option.settled)
~~~

[松键时间试算](../../plans/silver_city/pc_motion/sensitivity.py) 在最后一条指令应用前，从同一快照分支。返回提前、原时刻、延后一帧的停点与滑行距离。只列控制时长合法的情况。调用结束恢复环境。

在纯离线调用中，步态直接填入 `gait="walk"` 或 `gait="run"`，冲刺使用 `sprint=True`。步行中进入冲刺时，将后续的普通档位设为 `run`，避免持续重发步行请求。保存有效的按键或决策时间差。`advance` 接收前后、左右的归一化输入，`look_yaw` 是单次镜头输入，`dt` 单位为秒。与本地引擎交接时，使用脚底 XYZ、相机偏航与俯仰、角色偏航、水平速度、步态作为起点。地图约束由入口外的世界层负责。此模块只返回预测，不发送动作。


## 全图与地面约束

复用地图线程的 PC 1.0.0.25 解析与烘焙流程，单独构建了 [1.0.0.28 地图](../../plans/silver_city/data/extracted/pc-1.0.0.28/navigation/)。36,484 份文件与新包哈希相同，替换 2 份变化的 umap，复核 20 个删除标记，新纳入 12 个样条相关引用。重新解出 5,710 份 Pak 补充输入，其中 5,700 份与旧版相同。重建后的 Detour 和导航锚点与旧版逐字节一致，版本摘要单独计算。详见 [输入差异](../../plans/silver_city/data/extracted/pc-1.0.0.28/navigation/input-comparison.json)。

静态碰撞 5,435,931 个三角形，步行面 834,775 个三角形、313,870 个多边形。地图线程的规划器在新数据上通过 48 条街区、32 条重叠楼层与 16 条长路线测试。页面运行时用 Detour 在同一整图上独立查路，路径长度和走廊可能与分区规划器不同。每 50 ms 更新方向，60 Hz 积分，以 moveAlongSurface 限定连续移动，并在所在面回读高度。边界允许沿面滑动，界面统计修正帧。坡度暂不改变水平速度。终点要求水平距离不超过 35 cm，Z 差不超过 30 cm，且已停稳。

[离线世界回归](../../dist/silver_city/motion28-research/engine-parity.json) 覆盖 184.91 m 街区、55.41 m 同 XY 换层、1714.46 m 跨城路线和一个断连孤岛。没有实机跑完整条路线。地图仍标记 coverage_complete=false，363 个外部包引用和 1,319 个碰撞对象未解，动态障碍、未验证翻越、特殊通行均未作为可走边。地图仍有未验证的区域。

[浏览器的地面约束和离线试算](../../plans/silver_city/map-viewer/scripts/motion-surface.mjs) 在 21 个角色、3 档步态与 3 条路线的 189 种组合中，187 种第一次停稳即在圈内。其余两种允许短暂松键后再按一次，可把 189 种都停在圈内。试算不改写目标位置。界面保留第一次偏差，可取消勾选复核。跨城例为独立的单角色试验。所有数值只表示在相同模型内可达。

地图共载入 304 组实测与预测配对，含同一条实机输入在不同版本上的复算。按配对计，20,108 / 20,108 个实测采样位置可定位，覆盖 2 个局部多边形。该计数只用于检查世界坐标系和测试场地。

## 实机误差与回放口径

**表格按每次冻结版本分别统计，样本构成不同。** XY 距离单位为厘米。每格先列中位数，再列 P95。P95 取从小到大第 ⌈0.95 × n⌉ 项。一个片段只算一次。开发复测与历史盲验包含相同记录，不能累加。

| 轮次 | 完整段 | 松键误差 | 滑行增量误差 | 停稳误差 | 最远停点 | 停点 ≤35 cm |
|---|---:|---:|---:|---:|---:|---:|
| 0.2.0 盲验 | 34 | 10.98 / 71.28 | 19.85 / 88.78 | 31.05 / 102.23 | 164.81 | 18 / 34 |
| 0.2.1 盲验 | 40 | 10.35 / 19.14 | 5.57 / 46.45 | 12.62 / 44.43 | 148.89 | 35 / 40 |
| 0.2.2 盲验 | 30 | 6.31 / 243.19 | 7.97 / 204.15 | 11.39 / 445.31 | 535.00 | 22 / 30 |
| 0.2.3 盲验 | 9 | 8.56 / 22.07 | 11.39 / 90.86 | 20.32 / 93.22 | 93.22 | 7 / 9 |
| 0.2.3 开发复测 | 191 | 3.95 / 20.40 | 5.08 / 26.71 | 6.91 / 40.90 | 111.86 | 180 / 191 |

- [逐轮数值](../../dist/silver_city/motion28-research/validation.json) 记录基线和新版本在同一批输入上的结果。第 2 轮对照中，0.2.0 到 0.2.1 的停点中位数由 51.90 降到 12.62，35 cm 内由 14 增至 35。第 3 轮的 0.2.2 在 gear_0 / gear_1 两条换档反打时出现 445.31 / 535.00 cm 退化。两条随后进入 0.2.3 的开发集。
- [0.2.3 冻结清单](../../dist/silver_city/motion28-research/freeze-v023.json) 固定五层模型文件摘要、配置和曲线指纹，以及 197 条去重记录的来源索引。191 条正常，6 条旧 Ctrl 切档未确认单列。0.2.3 已知记录中停点误差中位数 6.91、P95 40.90，最大 111.86，35 cm 内 180 条。旧版和新版的开发回放均采用同一组输入。该组已有 0.2.0 至 0.2.2 的部分旧盲验数据，0.2.3 的新盲验单列。
- [0.2.3 独立验收报告](../../dist/silver_city/pc-follow-20261216/audit-v023-report.json) 和[输入索引](../../dist/silver_city/pc-follow-20261216/audit-v023-inputs.json) 记录 24 条计划。完成 6 条换档折返、2 条长时间反向和 1 条短暂松键。另有 1 条因前台接管中断且已松键，14 条未执行。已完成的 9 条与此前 197 条无重复。同批 0.2.2 → 0.2.3 松键误差中位数 66.51 → 8.56，最终停点中位数 52.58 → 20.32。松键不超过 35 cm 从 3 条升至 9 条，停稳后从 2 条升至 7 条。9 条中 P95 即最大值。该轮覆盖换档难例，未验证后续直接切档接口。
- [逐段结果与时刻敏感性](../../dist/silver_city/motion28-research/validation-cases.csv) 保留提前和延后 1 帧的预测滑行距离。gear_5 在原时刻、延后 1 帧分别预测 70.35 和 161.55，实测 161.21。longrun_1 的预测范围 171.25 至 181.90，实测 106.21。后者仍有步相误差，不能仅靠一帧时差解释。所有正式分数按原时刻计算。
- [回放核验器](../../plans/silver_city/pc_motion/validation.py) 只读明确提供的完成报告、索引和对应记录。核对 SHA-256、首尾状态及控制间隔。仅首活动帧写入实测位姿和速度，随后逐条消费接受的决策。重复读取不额外施加输入。结束时保持预测档位，连续 `wait(3.5)` 到停稳。滑行增量比较两个位移向量，停点比较最终绝对坐标，两者口径不同。最后一个活动帧对应报告里的「松键」。
- 初始镜头空闲史未知，主结果统一设为 0。网页可以切换到 8 秒观察跟随差异。两条 sidechain 样本中没有手动转镜，实机镜头却转动了约 14°。与 8 秒初始空闲假设相比，默认设置下的横向偏差更大。不能看过实测结果后挑选更好的初始条件作为验收分数。
- [原始开发记录](../../dist/silver_city/motion28-research/development.html) 的口径另列。短窗口与早期轨迹使用上一帧已知镜头及步态，34 段留出记录中有 11 段后来用于指令层校准。首批 17 段指令回放在活动结束时的中位误差为原版 63.21、动作模型 26.26、0.2.0 指令模型 11.33 cm。这些数字不能代表松键后的预测停点。

## 本机复现

准备好本地数据后，以下命令可以重建对照页和主世界。历史实测回放还需要对应的报告、索引、冻结清单和原始记录。冻结清单对源码逐字节校验，仓库在 `pc_motion/.gitattributes` 中为相关模块保留 LF 换行。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$out = 'dist/silver_city/motion28-research'
$tests = 'dist/silver_city/pc-follow-20261216'
$reports = @(
    "$tests/audit-v020-report.json"
    "$tests/audit-v021-report.json"
    "$tests/audit-v022-report.json"
    "$tests/audit-v023-report.json"
)
& $py -m plans.silver_city.pc_motion.validation @reports --development "$out/freeze-v023.json"
& $py -m plans.silver_city.pc_motion.world --check --replays "$out/map-replays.json.gz"
& $py -m pytest tests/test_pc_posture.py tests/test_flat_motion.py tests/test_pc_motion.py -q -p no:cacheprovider --basetemp .pytest_tmp/motion28-pytest
~~~

若只需要离线查路和动作演示，`python -m plans.silver_city.pc_motion.world --check` 不需要实验日志。构建网页需要本地 DLL、WASM、参考表、烘焙导航和碰撞几何、Node.js 及 map-viewer 已安装的依赖。直接打开已生成的 HTML 不需要开发环境。要在相对链接之间跳转，请保留同目录的配套文件。

从已提取的数值源重建参考表和旧版校准结果时，可另行执行下列命令。

~~~powershell
$pc = 'plans/silver_city/data/extracted/verified-motion/pc-1.0.0.28'
& $py plans/silver_city/reproduction/python/export_pc_motion_evidence.py --version-root $pc
& $py -m plans.silver_city.pc_motion report --out "$out/reference"
& $py -m plans.silver_city.pc_motion.command_replay logs/silver_city/follow_20261216/ab-playback.json "$out/calibration.json"
& $py -m plans.silver_city.pc_motion.validate_posture --evening "$out/unseen-inputs.json" --out "$out/holdout"
& $py -m plans.silver_city.pc_motion.route_replay "$out/unseen-inputs.json" "$out/holdout/routes.json"
~~~

原始日志、密钥、提取数据、地图二进制和生成的独立网页都保留在本机。
