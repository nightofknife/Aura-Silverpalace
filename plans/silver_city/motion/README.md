# 平地移动实验室 v0.1

第一版用于回答两个问题。不同角色执行相同操作会走到哪里，镜头回正又会怎样改变后续移动方向。

**先打开离线调试器。** 在便携包中双击根目录的 `index.html`，在开发工作区中打开 `dist/silver_city/motion-v0.1/index.html`。浏览器内嵌 WebAssembly 和本次仿真所需的数值，支持断网使用。这里只在独立环境里模拟输入，不会连接游戏、控制游戏窗口或改动系统设置。

## 三个值得先看的实验

1. **直线起停**。从静止、朝向和镜头均为 0° 开始。拖动时间轴到 1 秒、2 秒和 2.5 秒，看起步加速和松键余滑。切换角色行可以看当前帧的速度、加速度和朝向。
2. **侧移与回正**。保持 D，选 Munin，在 8 秒附近单帧推进。角色最初沿 +Y 横移。镜头向角色转动后，同一个 D 会推动角色沿弧线行进。用参数面板关闭自动回正，即可比较直线和弧线。
3. **变向与冲刺**。四个角色共用一组操作。实线是已走轨迹，虚线是余下的模拟路径，空心小圆点标记当前焦点角色每满一秒的位置。箭头显示身体朝向，扇形表示镜头方向，速度方向不同时另画蓝灰箭头。斜视可查看示意胶囊体。

空格播放或暂停，左右键逐帧，滚轮缩放，拖动平移。点编辑按钮可编排最长 120 秒的输入序列。**手动操作**模式支持 WASD、Shift 冲刺、左 Alt 步行、拖动转动镜头，Esc 结束并保留最长 60 秒的回放。浏览器可见手柄时，使用左摇杆移动、右摇杆转向、按钮 0 冲刺。切出窗口会结束录制。手柄硬件和真实鼠标灵敏度未实机标定。

## 本轮模拟结果

使用 PC 1.0.0.28 的普通移动配置和曲线。初始速度为 0，帧率 60 Hz，步态 Run，分别测量 W 持续 1 秒和 2 秒时的位移，以及持续 2 秒后松键到停止的额外位移。侧移实验另从初始状态开始。

| 角色 | W 1 秒（米） | W 2 秒（米） | 余滑（厘米） | D 10 秒时镜头偏航 |
|---|---:|---:|---:|---:|
| Munin | 4.043 | 8.543 | 6.23 | 66.89° |
| Rosy | 4.150 | 8.786 | 6.49 | 67.47° |
| Lorin | 4.043 | 8.543 | 6.23 | 66.89° |
| Guna | 4.070 | 8.604 | 6.29 | 66.93° |
| Lisa | 3.975 | 8.389 | 6.06 | 66.77° |
| Morgane | 5.170 | 11.170 | 9.17 | 110.24° |

Munin 的两段 W 各持续 1 秒，无缝衔接时与连续 2 秒逐字节一致。中间松开 0.2 秒后，第二段结束位置约为 8.148 米。再次起步需要重新加速。按 D 满 12 秒后，开启回正时从原点到达约 (−8.66, 39.07) 米，关闭时为 (0, 53.54) 米。两个实验路程相同，终点不同。

**这些数值是模型预测。** 没有匹配的 PC 实机逐帧记录，暂时无法给出模型与真实游戏之间的误差。不同物理帧率也会有不同积分结果，例如 Munin 按 W 1 秒在 30、60、120 Hz 下约为 4.078、4.043、4.024 米。用实机日志验证时优先保留原始帧间隔。

## 训练和回放

以下命令在工作区根目录或解压后的 FlatMotion 目录运行。推荐 64 位 Python 3.12。便携包附 Windows x64 动态库，单角色接口只使用 Python 标准库。浏览器单文件无需 Python。

```python
from plans.silver_city.motion import MotionEnv

env = MotionEnv("Rosy", hz=60)
env.reset(position=(1000, 2000, 300), character_yaw=90, camera_yaw=135, camera_pitch=-15)
first = env.press("W", 1.0)
checkpoint = env.snapshot()
frames = env.press("W+D", 0.5, record=True)
env.move_camera(yaw=45, forward=1, duration=0.3)
env.press("S", 0.3)
print(env.wait(2).position)
env.restore(checkpoint)
env.switch("Guna")
print(env.step(forward=0.6, right=0.8, gait="Sprint", duration=0.1).as_dict())
```

- 坐标沿用厘米，+X 为初始前方，+Y 为右方，Z 保持初始值。角度用度，正偏航从 +X 向 +Y 旋转。相机输入为一段动作的总角度。俯仰正值向上。
- `reset` 支持初始平面速度 `velocity=(vx, vy)`、姿态和镜头闲置时间 `camera_idle`。角色可用数字 ID 或英文内部名。切换保留速度、位置、镜头和计时器，下一帧使用新配置。
- `step` 默认走一帧。方向轴范围为 −1 到 1，超过单位圆的输入归一化。步态可选 `Walk`、`Run`、`Sprint`。按键只在调用时段内生效，后续操作需要再次指定。按下 W 期间转镜头可同时传入 `forward=1`。
- `move_camera` 是角度输入，`mouse` 是原始计数乘灵敏度。显式 `look_activity` 决定镜头闲置计时是否被打断。省略时任何非零角度输入默认取强度 2。原始设备到游戏输入的转换尚未确定。
- 固定步推进遇到不足一帧的尾段会保留其实际时长。仅对相同时间步序列承诺确定性。`step_dt(dt, ...)` 一次处理一个原始采样帧，允许 0.000001 至 0.25 秒。
- `snapshot` 和 `restore` 保存和还原完整数值状态、角色和时钟。快照只适用于同一 ABI、配置指纹、帧率与参数。`record=True` 返回逐帧列表，省略则只复制最后一帧。

### 动作与实测 CSV

```powershell
python -m plans.silver_city.motion list
python -m plans.silver_city.motion run --character Rosy --case follow --hz 60 --out rosy.csv
python -m plans.silver_city.motion compare rosy.csv --out comparison
python -m plans.silver_city.motion demo
```

自定义时用 `--sequence actions.json` 替代 `--case`。每段依次是按键、秒数、步态、水平和垂直总转角。下面是一组可用输入。

```json
[["W",1,"Run",0,0],["",0.2,"Run",0,0],["W",1,"Run",0,0]]
```

仅叠加轨迹时在调试器导入 `time,x,y` 三列即可，单位为秒、厘米。会对齐起点，不旋转坐标。下方为命令行开环对照和浏览器「按输入重放」的完整最小列集。时间戳应严格递增，第一行为初始姿态，后续每行同时记录上个时间点到本时间点的操作和本帧末尾的实际姿态。

```csv
time,character,gait,forward,right,camera_dx,camera_dy,look_activity,x,y,z,character_yaw,camera_yaw,camera_pitch
0,Munin,Run,0,0,0,0,0,0,0,0,0,0,0
0.016666666666666666,Munin,Run,1,0,0,0,0,0.568888889,0,0,0,0,0
```

可选列 `vx,vy,yaw_idle` 用于种下初始速度和闲置时长，省略视为 0。示例第二行是仿真数据。应尽量从静止且尚未开始回正的状态采集，避免缺少上一段的插值历史。浏览器输入回放限单角色和 15,000 帧，命令行可切人。两者只在起点写入观测状态。后续实测坐标与朝向只计算误差。命令行输出 `predicted.csv`、`errors.json`，包含位置和角度误差的平均值、P95、峰值和终点值。

### 批量仿真和 Gymnasium

```powershell
python -m pip install numpy gymnasium
python -m plans.silver_city.motion bench --count 256 --frames 2400 --repeats 7
python -m plans.silver_city.motion.baseline
```

```python
import numpy as np
from plans.silver_city.motion.training import MotionBatch, COL
from plans.silver_city.motion.reach import FlatReachEnv

batch = MotionBatch(256, character="Guna", hz=60, skip=6)
actions = np.tile([1.0, 0.0, 0.0, 0.0, 0.0, 1.0], (256, 1))
states = batch.step(actions)
print(states[:, COL["speed"]].mean())

task = FlatReachEnv(character="Munin")
obs, info = task.reset(seed=42, options={"goal": (900, 0), "camera_yaw": 0})
obs, reward, terminated, truncated, info = task.step([1.0, 0.0, 0.0, 0.0])
```

每批共享一个角色参数，实例间状态独立。可用多个批次并行安排多角色。`MotionBatch` 输入六列依次是前后、左右、水平总角度、俯仰总角度、镜头活动强度、步态编号（0 步行、1 跑步、2 冲刺）。输出是只读视图，长期保存请复制。默认每次决策推进 6 个物理帧，60 Hz 时相当于 10 Hz 控制。

`FlatReachEnv` 为平面到点任务，动作四维分别为前后、左右、水平视角速度（满量程 180°/秒）、步态选择。各维范围 −1 至 1。步态以 ±1/3 为分界。观测依次为相机坐标系目标向量除以 1000、平面速度除以 1000、身体相对镜头角的余弦和正弦、回正激活标志、计时除以 8、回正速度除以 180、单帧回正量除以 10 和上帧步态编号除以 2。奖励为接近目标的米数减每步 0.01，进入半径 45 厘米额外加 5。默认最多 150 次决策。

## 物理依据和适用边界

| 项目 | 当前口径 |
| --- | --- |
| 角色参数 | PC 1.0.0.28 的 21 条常规角色记录。排除任务替身和实验体。只加载普通移动。 |
| 运动 | 速度受加速、摩擦转向、限速与松键制动影响。用帧末速度积分。身体根据期望移动方向和角差查询转向曲线。起步、转身和更新次序属于候选模型。 |
| 制动 | 摩擦倍率默认 2，子步上限 1/33 秒。来自安卓构造默认值。未确认 PC 运行时覆盖和独立刹车摩擦。 |
| 镜头 | 采用 PC 闲置阈值、速度和角差曲线，参考安卓回正算术。步行和跑步共用普通镜头，冲刺使用独立状态。进入冲刺时可以直接激活计时，不能把 2 秒理解为每次固定等待。平面坡度为零，默认俯仰限制为 −60° 至 50°。 |
| 胶囊体 | 安卓默认半径 42、半高 96 厘米。可在数值配置目录放置 `capsules.json`，例如 `{"1504":{"radius":36,"half_height":88}}`。示例为自定义值。只供外形及后续开发使用，未依据身高猜测尺寸。 |
| 未实现 | 墙体、楼梯、碰撞响应、跳跃、空中运动、根动画位移、相机碰撞、输入延迟和地图载入。暂不用于验证真实路线可达性。 |

## 复核和构建

便携包中的 `results/` 对应工作区的 `dist/silver_city/motion-v0.1/`。查看 `summary.csv` 汇总和 `traces/` 的六位角色逐帧记录。`checks.json` 记录 378 组模拟自回放，`verification.json` 对照浏览器和原生内核，`numeric-reference.json` 记录安卓局部数值检查。安卓原始二进制未随包提供。`baseline.json` 是规则控制器在 21 × 16 个随机目标上的闭环检查，未训练策略网络。`benchmark.json` 为本机单线程含 NumPy 接口的物理吞吐测试，不含渲染、碰撞、观测生成或策略推理。

原生库、WebAssembly 和网页可以按需重建。需安装 Zig 或 Python 的 ziglang 包。Windows 默认使用 Zig，Linux/macOS 原生库也可用系统 C++17 编译器。已验证 Windows x64，其他平台未实测。运行浏览器端到端测试需安装 Chrome 和 Playwright。

```powershell
python -m pip install ziglang==0.14.1 numpy gymnasium pytest playwright
python -m plans.silver_city.motion.build --web
python -m plans.silver_city.motion web
python -m pytest tests/test_flat_motion.py -q
python -m plans.silver_city.motion.verify_web
```

原生源码位于 `native/flat_motion`。Python 和调试器源文件位于 `plans/silver_city/motion`。数值数据默认从 `plans/silver_city/data/extracted/pc-1.0.0.28/motion/parsed` 加载。更换版本可传入 `Catalog(data_dir)` 或设置 `FLAT_MOTION_DATA`。便携包只带本版需要的数值配置，省去了其他资源引用。更换配置后需重新生成网页以更新内嵌数据。
