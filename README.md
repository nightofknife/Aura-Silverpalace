# 白银之城

白银之城是下一款 3D 大世界游戏脚本的工作名。这个目录从 [Aura-Resonance 的主线提交 d255e58](https://github.com/nightofknife/Aura-Resonance/tree/d255e58a0ad1ceee08234521c61616161f8a16ba) 提取运行时，保留原 [MIT 许可证](LICENSE)。

## Windows 桌面助手

[下载 Windows x64 便携包](https://github.com/nightofknife/Aura-Silverpalace/releases/latest) · [使用说明](desktop/使用说明.txt) · [构建与验证](desktop/README.md#构建)

完整解压后双击 `白银之城助手.exe`，等工作台显示「等待游戏」再启动游戏。助手默认先启动配套的 AuraHost，顶栏「宿主面板」可查看运行状态。游戏已先启动时，请退出游戏，等宿主就绪后再启动。

## 代码结构

| 路径 | 职责 |
| --- | --- |
| [自动游戏 → 自动玩游戏](docs/auto-play.md) | 按可选角色顺序升级、突破，剩余精力自动备料。分配咖啡和红藤行程，收取奖励并尽早购地。支持执行一轮和持续托管。 |
| [桌面助手](desktop/README.md) | 在「目标托管」规划角色养成，在「指定任务」选择历练、采集、咖啡、红藤或日常奖励。工作台显示任务进度和预算。 |
| [启动游戏](plans/silver_city/tasks/start_game.yaml) 和 [关闭游戏](plans/silver_city/tasks/close_game.yaml) | 启动并确认角色进入大世界。退出时关闭客户端、启动器并清理已核实的残留进程。 |
| [角色养成](docs/pc-character-growth.md) | 通过 Aura 任务规划角色等级、突破和技能，按预算调用[养成资源任务](docs/pc-growth-resources.md)。默认只预览。 |
| [日常奖励收取](docs/daily-rewards.md) | 检查或领取城市地产、城中漫游和侦探行令奖励。 |
| [材料采集](plans/silver_city/tasks/collect_materials.yaml) | 多选可再生材料，按背包增量核对采集结果。 |
| `packages/aura_core` | 加载 YAML 任务和服务，调度、取消、记录任务执行 |
| `packages/aura_game` | 在进程内或子进程中运行任务，读取目标状态和画面 |
| `plans/aura_base` | 输入映射、截图接口、OpenCV 模板匹配、ONNX OCR、识别结果与输入的同步 |
| `plans/silver_city` | 白银之城配置、桥接状态入口，以及后续该游戏的适配和任务 |
| [历练关卡导航](docs/pc-dungeon-navigation.md) | `tasks:dungeon_navigation.yaml` 从大世界打开历练，按完整名称或编号前往入口。目标留空可查看当前角色的关卡目录。 |
| [大世界历练](docs/pc-daily-preparation.md) | 日常筹备、潜质探索、行装整顿、手法积累共 24 关。桌面助手可选难度、按份数连续挑战。单次 YAML 任务保留一阶和 1 倍或 2 倍领奖。 |
| [单角色自动战斗](docs/pc-auto-combat.md) | 任务 `tasks:auto_combat.yaml` 用当前角色追击、释放技能和普攻，优先格挡或闪避。支持只读观察。 |
| [自动格挡、闪避与打断](docs/research/pc-combat-defense.md) | 任务 `tasks:auto_defense.yaml` 按敌人预警和接近距离选择动作，三项可独立开关，支持只读观察和离线回放。 |
| [大世界宝箱地图与开箱进度](docs/chest-atlas.md) | 导出宝箱 XYZ 和获取条件，读取当前角色进度，过滤已开箱并保留状态未知的点位。 |
| [PC 连续跟线](docs/research/pc-forward-policy.md) | 从前方 12 米的三维路线选择步态和镜头转向，沿线纠偏，分别检查到达、停稳和终点视角。 |
| [PC 移动模拟器](plans/silver_city/pc_motion/README.md) | 复现键鼠输入、角色步态和镜头响应，对照实测轨迹，支持离线训练与回放。 |
| [平地移动实验室](plans/silver_city/motion/README.md) | 独立的 C++ 运动和镜头模型、Python 批量接口、Gymnasium 到点任务及离线轨迹对照。支持 21 个角色，尚未做 PC 实机校准。 |
| [`native/silver_city`](native/silver_city/README.md) | Windows x64 C++ DLL、C 接口和原生示例程序，支持后台截图、设置页操作和限时移动输入。带回执的 XY 点击和拖动需要游戏侧接收端 |

原生应用可直接使用 [AuraSilverPalace 的头文件和导入库](native/silver_city/README.md#原生调用)，整个调用过程无需 Python。支持范围见[原生实机记录](docs/research/native-dll.md)。已有 Aura 任务仍使用下方的适配器。

原生 SDK 1.2 增加了[只读坐标检查](native/silver_city/README.md#只读检查坐标)。[国服 1.0.0.17 实机结果](docs/research/pointer-integration.md)显示，当前游戏没有注册内部接收端。后台点击设置齿轮没有打开页面，拖动音乐滑杆没有改变音量。

[发行包清单和实机复核](docs/research/release-plugin-observations.json)记录了当前客户端的接入条件。能编译测试客户端的团队可参考 [UE 模块接入与验收](native/silver_city/ue/INTEGRATION.md)。

白银之城使用 `runtime.provider: bridge`。[适配器](plans/silver_city/src/services/bridge_adapter_service.py) 在 Aura 进程中运行，通过 WGC 读取游戏画面，向游戏窗口投递按键，通过 Windows 无障碍接口调用按钮。目标进程、路径片段和窗口类见 [config.yaml](plans/silver_city/config.yaml)。

[键鼠输入路径与接入点评估](docs/research/input-routing.md) 追踪了 1.0.0.17 版的界面控制器、原生输入中心和实际按键结果，附有[脚本调用位置与测量数据](docs/research/input-observations.json)。

## 启动游戏和关闭游戏

桌面版在「指定任务」中选择，助手会按需启动常驻宿主。命令行用户请先运行配套的 AuraHost，再在管理员终端执行下方对应的一条命令。请保持账号已登录。关闭任务可以在客户端或宿主已退出时单独运行。命令行提交关闭任务会直接请求退出，请先保存进度。

~~~powershell
& .\.venv\Scripts\python.exe cli.py run silver_city tasks:start_game.yaml
& .\.venv\Scripts\python.exe cli.py run silver_city tasks:close_game.yaml
~~~

启动任务最多等待 5 分钟。只有连续两次确认大世界主界面、地图和角色可控状态才返回 `world_ready`。关闭任务会退出官方启动器，按进程身份、安装路径和签名清理残留，保留常驻宿主。详见[桌面操作说明](desktop/README.md#启动游戏和关闭游戏)。

## Aura 任务适配器的支持范围

游戏可在前台或后台运行。切换窗口不会停止任务。最小化后，任务会在仍能读取有效状态时继续。需要实时画面、窗口坐标或操作回执的步骤若无法验证，会停止并提示原因。需要手动接管时，请先在桌面助手中点击「停止任务」，等待控制释放。定向输入始终发给已绑定的游戏窗口。

| 操作 | 当前行为 |
| --- | --- |
| 后台截图 | 游戏失焦、被其他窗口遮挡时直接取帧，无需置顶或移动游戏。 |
| 实时移动状态 | [实时只读采样](docs/research/live-motion-sampling.md)直接读取位姿、速度、接地、移动模式、跳跃许可、输入屏蔽和关卡名。采样不截图，不发按键。 |
| 后台按键 | 投递给绑定的游戏窗口，支持按下、释放和单次按键。实测设置页 Q、E 和 Esc。 |
| 后台按钮 | 按客户区坐标查找游戏提供的可访问按钮，调用其默认动作。实测 1280×720 登录页的设置齿轮，被其他窗口遮挡也可操作。 |
| 后台手柄 | 实测可从 Q/E 切换到手柄模式，切页、选中并调节音乐音量、展开和取消画质菜单。手柄对整个系统可见。 |
| 后台镜头 | 支持相对转角、绝对朝向、对准世界 XY 和限时转动。实测 PC 1.0.0.26 大世界键鼠界面，游戏失焦且未最小化。 |
| 后台角色移动 | [实测八方向、步态切换、自定义方向、冲刺、跳跃、跑跳转向及停车](docs/research/background-movement.md)。保留带时间戳的脚底位置与镜头角度，支持离线回放。 |
| 连续移动与训练采样 | [连续控制与采集](docs/research/continuous-movement.md)支持途中改方向、切步态、调镜头，直接读取角色移动组件，记录同步操作和结果。 |
| 神经网络辅助短程移动 | [训练与实测](docs/research/neural-movement.md)覆盖预判滑行、自动跑走切换和途中改道。任务 `tasks:steer_ground.yaml` 接收同层无遮挡的目标脚底 XYZ，检查 `steering.position_ok` 确认实测停点。 |
| 连续跟随地面路线 | [PC 路线网络和实机验收](docs/research/pc-forward-policy.md)。`tasks:follow_ground_path.yaml` 接收 XYZ 折线。中间顶点只描述路线，沿线偏离会自动修正。分别检查终点到达、停稳位置和可选的视角。 |
| 鼠标移动、右键、拖拽、文本输入 | 窗口适配器尚未支持。没有系统键鼠兜底。 |

**不要用坐标盲点弹窗或切页。** 登录页上层的某些按钮不出现在可访问接口中。点击“声音”标签时，游戏曾返回覆盖 1279×720 的底层登录按钮。适配器现在拒绝占客户区一半以上、越出客户区或位置已变化的控件。这个检查不能排除所有同位置的底层控件。任务仍需核对操作前后的画面，设置页切换请用 Q/E。

### 实时移动状态

已有游戏服务且当前终端能连接时，以下命令按 20 Hz 连续输出，每行一个 JSON 状态，按 Ctrl+C 结束。

```powershell
& .\.venv\Scripts\python.exe tools/silver_info.py motion --hz 20 --follow
```

只取一段观测可用 `tools/silver_info.py motion --duration-ms 2000 --samples`。对应的只读 Aura 任务为 `tasks:silver_motion_state.yaml`，查看 `run.detail.final_result.user_data.motion.latest`。接地看 `support.grounded`，实际三轴速度看 `velocity.xyz_cm_s` 和 `velocity.source`，输入权限看 `control`。未知值保留为 `null`。详见[调用、字段和实测](docs/research/live-motion-sampling.md)。

### 连续移动与训练采样

已确认净空的路线可调用 `session.follow_ground_path(path)`。默认网络持续按 W，用镜头转向，选择停止、走路、跑步或疾跑。支持带高度的前瞻点、终点朝向或指定注视点。详见[新网络的训练、调用和六路线实测](docs/research/pc-forward-policy.md)。仍可显式传入自定义 `policy` 和 `on_arrival`，参见[原八方向控制与模拟器对照](docs/research/pc-path-following.md)。

已有 `SilverCitySession` 可调用 `session.drive_character(policy, duration_ms=...)`。回调根据新鲜状态返回 `Drive`，保留未改变的按键，返回 `None` 停止。短程复现用 `tasks:continuous_movement.yaml`。默认记录保存在 `logs/silver_city/drive/`。步态读 `support.gait`，实际速度读 `velocity`。详见[连续输入、实机验收与训练数据导出](docs/research/continuous-movement.md)。

### 后台角色移动

当前适配中文键鼠大世界和按住左 Shift 持续冲刺的游戏设置。游戏窗口可在前台或后台，请勿最小化。在开阔平地运行下列 PowerShell 7.3+ 示例，可让角色向前移动并右转 14°。方向键松开后角色还可能继续前进。

```powershell
& .\.venv\Scripts\python.exe cli.py run silver_city tasks:background_movement.yaml --inputs '{"forward":1,"duration_ms":800,"yaw":14,"include_samples":true}'
```

`run.detail.final_result.user_data.movement` 包含实际移动方向、距离、停止后的坐标和可选轨迹。可用 `{"jump":true}` 原地跳，`{"forward":1,"sprint":true}` 持续冲刺，`{"operation":"stop"}` 请求停止。详见[任务参数和实机记录](docs/research/background-movement.md)。

[移动状态感知设计](docs/pre-design/movement-state.md)包含实时和离线共用的数据契约。以下命令回放旧版动作回执，无需启动游戏。

```powershell
& .\.venv\Scripts\python.exe tools/silver_motion_replay.py docs/research/movement-sprint-jump.json
```

### 后台镜头

游戏停在大世界，保持窗口未最小化。下面的 PowerShell 7.3+ 示例让镜头右转 30°、向下看 5°。脚本使用已有桥接，需有权连接游戏进程的本地服务。

```powershell
& .\.venv\Scripts\python.exe cli.py run silver_city tasks:background_camera.yaml --inputs '{"mode":"relative","yaw":30,"pitch":-5}'
```

寻路时传 `{"mode":"point","x":136485.52,"y":32538.64}`，按角色当前坐标计算朝向，单位为厘米。已知世界角度可传 `{"mode":"absolute","yaw":90}`。省略俯仰角会保持原俯仰。查看 `run.detail.final_result.user_data.camera` 的 `verified`、`yaw_error` 和 `pitch_error`。任务只转镜头，不驱动角色。

右上角 Alt 快捷栏展开时镜头可能不响应。任务默认在识别到展开状态、用户未按住 Alt 时向游戏窗口轻按一次 Alt，确认收起后再转向。详见[后台镜头接口和实机验收](docs/research/camera-control-focus.md)。

### 可选的后台手柄

手柄操作当前选中的控件。从 Q/E 界面开始也可以在后台接入。第一次 LB 可能只把提示切到 LB/RB，先看页面标题和选中框再决定下一步。可用单键任务，也可[在一次连接中逐步操作](docs/research/background-gamepad.md#接入与限制)。不需要 Poco 或无障碍配置，不修改游戏文件。

需要 Windows 上已有可用的 ViGEmBus 驱动。在装好主依赖的虚拟环境中单独安装 [vgamepad](https://pypi.org/project/vgamepad/)。下面的命令跳过驱动安装。

```powershell
$python = '.\.venv\Scripts\python.exe'
$env:VGAMEPAD_SKIP_VIGEMBUS_INSTALL = 'true'
& $python -m pip install -r requirements/optional-gamepad.txt
```

**手柄是系统级设备。** 其他支持手柄的程序也可能响应，Steam 或其他映射工具还可能将手柄转为键鼠事件。请避开这类程序和映射。已有 XInput 手柄时任务会停止。普通截图、按键和按钮任务不会连接手柄。保留全局 `runtime.gamepad.enabled` 的关闭状态。

游戏需处于窗口模式且未最小化，Aura 与游戏需有相同权限。切换窗口不会中断手柄操作，其他支持手柄的应用也可能收到输入。以下 PowerShell 7.3+ 示例从“声音”页发一次 LB，随后截图检查是否已切到“图像”。每次运行都需要显式传入布尔值 `true`。

```powershell
& $python cli.py run silver_city tasks:background_gamepad.yaml --inputs '{"button":"lb","allow_system_gamepad":true}'
& $python cli.py capture silver_city --output after-lb.png
```

支持 `lb`、`rb`、`dpad_up`、`dpad_down`、`dpad_left`、`dpad_right`、`lt`、`rt`、`a`、`b`。A 与 B 的含义由当前游戏界面决定。仅在已核对选中框和按键提示后操作。

成功时查看 `run.detail.final_result.user_data.gamepad` 里的 `released`、`detached` 和前后帧 ID。任务核对了 Windows 的按下、释放、断开和新画面到达，`game_effect_verified` 仍为 `false`。业务任务还需识别新画面。遇到 `input_result_unknown` 先复核游戏，避免重复确认。仅凭命令行退出码无法判断任务是否成功。

### 可选的 Poco 按钮校验

[12 次实测与需求评估](docs/research/poco-capabilities.md) 记录了登录页、图像页、声音页和画质菜单的差异。打开设置后，底层齿轮的坐标仍然匹配。使用前应先判断当前页面和遮挡情况。

在白银之城 PC 1.0.0.17 的 1280×720 登录页上，游戏进程的 TCP 5001 接口响应了 Poco 的版本查询和可见控件查询。版本为 `1.0`。发送一次标准 `Click` 后只收到请求 ID 和协议版本，后续三张新画面都停留在登录页。[Poco 的 Unreal 端实现](https://github.com/AirtestProject/Poco-SDK/blob/e0ef11802a7cf46663147037172b06c8cf17223c/Unreal/PocoSDK/Source/PocoSDK/Private/PocoManager.cpp) 仅处理 `GetSDKVersion` 和 `Dump`。项目不通过该端口发送输入。

如需交叉检查按钮，可在 [config.yaml](plans/silver_city/config.yaml) 将 `runtime.input.windows.poco_button_guard` 设为 `true`，默认关闭。它仍要求启动时启用无障碍。普通自检、按键和截图不会读取 Poco 控件树。

启用后，每次通过初步检查的 MSAA 按钮调用前，[校验器](plans/silver_city/src/services/poco_button_guard.py) 会核对本机连接所属游戏进程，读取一次当前可见控件树，在内存中计算按钮边界，不保存界面树或控件文本。要求点击位置匹配的按钮与 MSAA 四条边相差均不超过 2 个物理像素。读取失败、结果冲突或没有匹配按钮时会停止。两种接口都可能返回底层控件，位置相符也不能保证当前控件可交互。

实测读取一次得到 149 个节点，齿轮中心约为 (1238, 220.8)，尺寸 48×48。已使用脱敏几何数据离线回放，未实机验证同时启用 Poco 校验和 MSAA 调用的组合。

## SimulateClickTab 单次调用（注入 + Hook）

[`native/tab_hook`](native/tab_hook/README.md) 提供面向 PC 1.0.0.25 的标签切换工具。构建后由 Python 发起普通 `LoadLibraryW` 注入，DLL 在目标进程内 Hook Lua 5.4 的 `lua_pcallk` 入口，在游戏线程执行单次调用。工具不发送系统键鼠事件，不激活或移动游戏窗口；每次 `click-tab` 最多调用一次 `SimulateClickTab`，超时不重发。缺少 Lua 接口、签名不匹配或注入失败时返回 `available: false` 及原因。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1
$python = '.\.venv\Scripts\python.exe'
& $python tools\silver_tab.py status
& $python tools\silver_tab.py tabs
& $python tools\silver_tab.py click-tab --index 2
& $python tools\silver_tab.py --backend mock click-tab --index 2
```

一键持续绑定（自动申请管理员权限、注入、心跳、游戏重启后重连）：

```powershell
.\hook_silver_tab.cmd
```

当前受 ACE 保护的客户端先通过 [Start-SilverPalace-Guarded.cmd](Start-SilverPalace-Guarded.cmd) 启动，guard 启动脚本会在 guard Hook 确认后、ACE 加载前注入 `auratab.dll`；已有桥接时绑定脚本直接连接，缺少桥接时的普通运行期注入会被后续模块加载保护拦截。

`auratab.dll` 现在是常驻宿主：管道、Lua `lua_pcallk` Hook 和游戏线程队列留在宿主里，`Q`/`T`/`C`/`E`/`LOOK`/`MOVE`/`CLEAR`/`KEY_CLICK`/`KEY_RELEASE` 的业务实现放在可替换的 `auratab_payload.dll` 中。宿主从自身目录加载默认负载，并提供 `STATUS` 和 `RELOAD` 控制命令。开发中修改功能后可以重新构建一个带唯一文件名的 payload，在游戏进程内切换，不需要重启游戏；现有 Python/CLI/Aura 调用方式保持不变。

```powershell
python tools\silver_dev.py status
python tools\silver_dev.py reload native\tab_hook\build\payloads\auratab_payload_dev_001.dll
python tools\silver_dev.py build-reload --tag dev   # 需要 native\tab_hook\build.ps1 的 MSVC 工具链
```

细节和负载 ABI 约束见 [native/tab_hook/README.md](native/tab_hook/README.md#常驻层与可热切换负载)。

对应的 Aura 任务为 `tasks:silver_tab_status.yaml`、`tasks:silver_tab_tabs.yaml`、`tasks:silver_tab_click.yaml`。侦探指南页面读取 `TabSelectIndex`，模拟/页面映射层为通用工具栏保留 `SelectIndex`。独立 Lua 夹具已验证注入、Hook、正常切换、同项、越界、条目缺失、超时及不重试；**PC 1.0.0.25 的实机 Lua 注入与标签切换尚未验收**。

## 角色坐标与镜头姿态（统一接口）

[`tools/silver_info.py`](tools/silver_info.py) 提供统一的 JSON 信息接口，按需读取当前主世界的角色坐标、角色姿态和镜头姿态。它连接已提前注入的 `aura_tab_bridge`；使用 `guarded_launch.ps1` 启动时，脚本先确认 guard Hook 安装，再在 ACE 加载前注入 `auratab.dll`，接口不会在游戏运行后期重新注入 DLL。读取过程不发送系统键鼠事件，也不移动系统鼠标。

字段省略时返回全部字段；也可以只请求所需字段。字段选择会传入游戏内 Lua 脚本，只调用对应的读取方法。

| 字段 | 含义 | 单位 / 基准 |
|---|---|---|
| `character_location` | 玩家角色位置（胶囊中心）X/Y/Z | `cm` / `character_capsule_center` |
| `feet_location` | 玩家脚底位置 X/Y/Z | `cm` / `feet` |
| `character_rotation` | 角色旋转 pitch/yaw/roll | `deg` |
| `character_direction` | 角色前向单位向量 X/Y/Z | `unit_vector` |
| `camera_location` | 镜头位置 X/Y/Z | `cm` |
| `camera_rotation` | 镜头旋转 pitch/yaw/roll | `deg` |

- `character_location` 来自 `RoleManager:GetCharacterLocation()`；实测 `GetCurrentCharacterLocation()` 与其值一致，接口不重复输出。
- 角色中心到脚底的高度差在已测样本中为 `96 cm`。
- 镜头姿态来自 `RoleManager:GetCameraLocationRotation()` 的后三个返回值，与角色旋转独立；只移动镜头时角色字段保持不变。
- 每个请求字段都有独立的 `available`、`value`、`unit`、`reference`、`reason` 和 `detail`。
- 请求的字段全部读取成功时 `ok` 和 `available` 为 `true`；部分字段缺失时仍返回已读字段，缺失字段列入 `missing_fields`。
- `status` 的 `available` 表示桥接已连接且底层 `eval` 传输可用；`lua_ready` 表示 Lua Hook 是否已初始化。Hook 采用首次查询时惰性初始化。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python tools\silver_info.py status
& $python tools\silver_info.py pose
& $python tools\silver_info.py pose --fields character_location,feet_location,camera_rotation
& $python tools\silver_info.py pose --field camera_rotation --field character_location
'{"command":"pose","fields":["camera_rotation"]}' | Set-Content -LiteralPath "$env:TEMP\silver-info-request.json" -Encoding utf8
& $python tools\silver_info.py request --json-file "$env:TEMP\silver-info-request.json"
& $python tools\silver_info.py --backend mock pose --fields camera_rotation
```

统一 JSON 请求格式：

```json
{"command": "pose", "fields": ["character_location", "camera_rotation"]}
```

`fields` 可以省略或传 `all` 获取全部字段。`request` 命令也接受 `fields` 为逗号分隔字符串或 JSON 数组。

对应的 Aura 任务为 `tasks:silver_info_status.yaml`、`tasks:silver_info_pose.yaml`；Aura 动作名为 `silver_info_status`、`silver_info_pose`，其中 `silver_info_pose` 的 `fields` 是可选逗号分隔字符串，默认 `all`。当前 1.0.0.26 客户端的 Lua Hook、坐标和镜头姿态读取已在实机验证；独立 Lua 夹具覆盖了字段选择、全字段读取、部分失败、超时与 JSON CLI。

同一桥接还提供原始输入命令 `LOOK`、`MOVE`、`CLEAR`，以及通用逻辑键命令 `KEY_CLICK`、`KEY_RELEASE`。`LOOK` 和 `MOVE` 直接透传 `InputSystem.SimulateLookInput` 和 `SimulateMoveInput` 的轴值。`KEY_CLICK` 接受 `ELogicKey` 名称或数字值，内部使用 `SimulateLogicKeyInput` 的 `Pressed` 和 `Released`，不包含业务动作别名。命令格式见 [native/tab_hook/README.md](native/tab_hook/README.md#原始输入桥接)。实测游戏失焦时 `MOVE` 可驱动角色，快捷栏收起时 `LOOK` 可转动镜头。[后台镜头任务](#后台镜头)会在停稳后核对角度。后台坐标点击/拖动的 Slate 虚拟指针方案和读取统一计划见 [Slate 指针方案](docs/research/background-pointer-slate.md)，宿主 ABI v2 的游戏线程回调已实现。

## 启动

在 Windows 仓库根目录运行。游戏以管理员权限运行时，后台输入也需要相同权限。普通权限下仍可读取未最小化窗口的画面。

```powershell
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements/runtime.txt
& $python cli.py tasks silver_city
```

### 关闭 ACE 用户态模块（guard 启动）

直接替换磁盘上的 `ACE-Base64.dll` 会被启动器判为文件损坏。关闭游戏后双击根目录 [Start-SilverPalace-Guarded.cmd](Start-SilverPalace-Guarded.cmd)，再在打开的启动器里点“开始游戏”；脚本会在游戏加载 ACE 前注入 guard，将加载重定向到工作区空壳，并在确认 guard Hook 后注入 `auratab.dll`。说明见 [native/ace_guard/README.md](native/ace_guard/README.md)，完整启动链和 Lua Hook 方案见 [ACE 守卫与 Lua Hook 方案](docs/ace-hook-and-lua-bridge.md)。

只使用截图和按键时可正常启动游戏。**需要后台按钮时**，先关闭游戏客户端，保留官方启动器。在终端运行以下命令，按提示通过启动器启动游戏。参数是含有 `SilverPalaceClient.exe` 的目录。

```powershell
& $python tools/prepare_silver_city.py 'D:\game\SilverPalaceLauncherCN\Silver Palace'
```

[启动工具](tools/prepare_silver_city.py) 在用户配置 `SilverPalace\Saved\Config\WindowsClient\Engine.ini` 的 `[ConsoleVariables]` 中临时启用 `Accessibility.Enable=1`。它不替你登录。主窗口出现后恢复原文件，下一次启动若仍需按钮，请再次使用工具。默认等待 180 秒，可用 `--timeout` 调整。超时、正常异常或 Ctrl+C 时也会尝试恢复。若进程被强制终止或文件有其他改动，请先检查同目录的 `Engine.ini.aura-backup`，不要覆盖并行修改。

UE 无障碍支持为实验性功能。1.0.0.17 客户端曾在批量读取控件树期间崩溃一次，具体原因未确定。正式实现只读取目标窗口的根信息和指定位置，不批量遍历控件或查询其他应用。参考 [UE 屏幕阅读器支持](https://dev.epicgames.com/documentation/en-us/unreal-engine/supporting-screen-readers-in-unreal-engine) 和 [MSAA 单点查询](https://learn.microsoft.com/en-us/windows/win32/api/oleacc/nf-oleacc-iaccessible-acchittest)。

## 验证

```powershell
& $python cli.py run silver_city tasks:bridge_status.yaml
& $python cli.py capture silver_city --output before.png
```

在 `run.detail.final_result.user_data.bridge` 查看截图状态 `ok` 和 `input.capabilities`。其中 `keyboard` 表示键盘通道可用，`accessible_button` 表示检测到 Slate 提供程序，具体控件是否能调用还需按点检查。`absolute_pointer` 始终为假。若 `input.health.buttons.code` 为 `bridge_accessibility_unavailable`，请先检查权限和启动方式。截图输出路径必须尚不存在。

以下为 PowerShell 7.3+ 默认参数传递模式下的示例。请逐步执行并核对截图。只有当前画面是 **1280×720 登录页且齿轮在 (1238, 220)** 时才使用下面的按钮坐标。

```powershell
& $python cli.py run silver_city tasks:background_button.yaml --inputs '{"x":1238,"y":220}'
& $python cli.py capture silver_city --output settings.png
```

确认进入设置“图像”页后，可用 E 切到“声音”，用 Q 返回“图像”。Esc 退出设置。

```powershell
& $python cli.py run silver_city tasks:background_key.yaml --inputs '{"key":"E"}'
& $python cli.py capture silver_city --output audio.png
```

`invoked: true` 表示调用已返回，`queued: true` 表示按键已投递。两者都不能证明业务结果。收到 `bridge_button_ambiguous` 时未执行操作，收到 `input_result_unknown` 时先回读画面，切勿重复点击。

## PC 移动实机核对

连续跟线默认使用 `route_xyz_v2`，20 Hz 控制，镜头水平上限 120°/秒、俯仰上限 64°/秒，步长 0.01。[双轴镜头](docs/research/pc-motion-look.md)已实机标定。631.40 米宽路的实机整圈记录来自 v1，v2 的 12 次整圈通过来自离线模拟。详见[路线、训练和验收结果](docs/research/pc-forward-policy.md)。

[主世界模拟与 PC 键鼠实测](docs/research/pc-motion28.md) · [从源码编译、采集与对照](plans/silver_city/pc_motion/README.md) · [采集器源码](plans/silver_city/pc_motion/capture.py)

在仓库根目录安装 `ziglang==0.14.1` 后，执行 `python -m plans.silver_city.motion.build --web` 编译。记录实机输入和位姿只需 Python 标准库。生成报告或重放对照时还需本地 PC 1.0.0.28 数值表，详见核对说明。新版指令模型在局部地面做过实机回放验证，原版平地模型单独保留。

## 平地移动实验室 v0.1

[下载离线调试器](https://github.com/nightofknife/Aura-Silverpalace/releases/download/flat-motion-v0.1/index.html) · [Windows x64 便携包](https://github.com/nightofknife/Aura-Silverpalace/releases/download/flat-motion-v0.1/FlatMotion-v0.1-win64.zip) · [使用与验证说明](plans/silver_city/motion/README.md)

用浏览器打开下载的 `index.html` 即可比较 21 个角色的平地移动。选「侧移与回正」观察镜头对轨迹的影响，或点「手动操作」录制自己的输入。模拟采用 PC 1.0.0.28 数值配置和安卓端验证过的部分计算规律，尚未接入地图碰撞或完成 PC 实机校准。

源码构建需要三份精简数值表。将便携包解压到独立目录，从解压后的 `FlatMotion/plans/silver_city/data/extracted/pc-1.0.0.28/motion/parsed/` 复制 `characters.json`、`curves.json` 和 `camera-assist.json` 到仓库的相同相对路径。已有本地完整导出时可直接使用，无需覆盖。构建和测试命令见[复核和构建](plans/silver_city/motion/README.md#复核和构建)。

## PC 地图与寻路复现

[PC 1.0.0.25 复现指南](plans/silver_city/reproduction/README.md)包含从本地容器解包、恢复碰撞和移动端点，到重建步行网格、生成离线灰盒及运行长路线压测的命令。使用时在本地提供游戏安装目录和对应版本的密钥包。

## 开发说明

- 正式输入不依赖系统光标位置，不请求前台焦点。按键关闭时释放会话仍持有的键。后台按钮通过 `app.click(x, y)` 调用，只接受带明确客户区坐标的单次左键语义。
- 默认不还原或移动最小化窗口。原生最小化时 WGC 会停帧。可选的 `runtime.capture.windows.minimized_snapshot` 会暂时在屏幕外还原、取帧、再最小化，结果带 `offscreen_snapshot` 标记。
- 使用 `python -m unittest discover -s tests` 运行离线测试。OCR 可选依赖为 `requirements/optional-vision-onnx-cpu.txt`，模型和元数据放入 `models/ocr/` 对应子目录。
- 共用的 Windows 后端与雷索纳斯的本地管道客户端仍在 `plans/aura_base`。白银之城普通截图与按键可独立使用。角色坐标、朝向、速度和步态已接入[实时采样](docs/research/live-motion-sampling.md)，路线对接见[导航与角色移动控制器](docs/pre-design/navigation-motion-handoff.md)。
