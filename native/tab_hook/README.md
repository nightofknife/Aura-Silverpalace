# Lua 5.4 Hook、原始输入桥接与 SimulateClickTab（注入 + Hook）

面向白银之城 PC `1.0.0.25` / `1.0.0.26` 的标签切换、原始输入桥接与 Lua 工具。标签页面是侦探指南主面板
`UMG_DetectiveGuideUI_MainPanel_V2`；Python 侧同时定义了通用工具栏的
`SelectIndex` 字段映射。当前 1.0.0.26 客户端已实机验证 Lua Hook 和角色/镜头读取，
侦探指南标签点击仍以独立夹具验证为主。

真实客户端通过 [`native/ace_guard`](../ace_guard) 的启动流程使用本 DLL：guard 把
`ACE-Base64.dll` 重定向到空壳，并在确认自己的 Hook 安装后、ACE 加载前提前注入本 DLL。
普通运行期 `LoadLibraryW` 注入路径用于独立夹具和未经过该保护的环境。

## 常驻层与可热切换负载

从开发版开始，`native/tab_hook` 分成两层：

| 产物 | 职责 |
| --- | --- |
| `build/auratab.dll`（宿主） | 启动期注入；持有命名管道、唯一的 `lua_pcallk` Hook、游戏线程队列、超时控制和 payload 加载器。 |
| `build/auratab_payload.dll`（负载） | 实现 `Q`/`T`/`C`/`E`/`LOOK`/`MOVE`/`CLEAR`/`KEY_CLICK`/`KEY_RELEASE` 的校验、Lua 模板和 JSON 回执；不持有 Hook 或常驻线程。 |

宿主通过 `\\.\pipe\aura_tab_bridge_<pid>` 继续提供原有业务命令，并新增：

| 控制命令 | 用途 |
| --- | --- |
| `PING <ms>` | 返回宿主、当前负载、generation 和 `lua_ready`。`protocol` 保持 3。 |
| `STATUS` | 返回当前宿主/负载信息、已加载负载数和加载器类型。 |
| `RELOAD [auto\|loadlibrary\|manual] <path>` | 加载并切换新负载；省略路径时使用默认负载路径。 |

行为约定：

- 宿主先从自身目录加载 `auratab_payload.dll`；`AURA_TAB_PAYLOAD` 可覆盖初始负载路径，`AURA_TAB_LOADER` 可选择 `auto`（默认）、`loadlibrary` 或 `manual`。
- `auto` 先尝试普通 `LoadLibraryW`；加载失败再使用宿主内的手动 PE 映射作为开发期回退。两条路径都校验 payload 导出和 ABI。
- 新负载初始化成功后才切换 active 指针；初始化失败、ABI 不匹配、导出缺失或文件无效时保留旧负载和 generation。
- 旧负载为了安全保持映射到进程退出，第一版不做卸载；`STATUS` 的 `loaded_payloads` 可观察累计数。因此每次开发构建应输出唯一文件名。
- 负载层不自行安装 Hook、不创建常驻线程，也不依赖跨版本失效的全局状态；需要游戏 Lua 时通过宿主 C ABI 的 `run_lua` 服务。当前宿主和负载 ABI 版本均为 2，新增 `run_on_game_thread(callback, user, timeout_ms)`，供后续 native 指针模块在游戏线程上调用 Slate。
- `RELOAD` 与当前业务请求串行执行；现有 Python 客户端、CLI 和 Aura 任务不需要改变。

开发期常用命令：

```powershell
# 仅构建一个新的带时间戳负载（build.ps1 需要 Visual Studio 2022 x64 工具链）
powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1 `
    -PayloadOut native\tab_hook\build\payloads\auratab_payload_dev_001.dll -PayloadTag dev_001

# 查看宿主和当前负载
python tools\silver_dev.py status

# 在游戏进程内切换负载；不需要重新注入或重启
python tools\silver_dev.py reload native\tab_hook\build\payloads\auratab_payload_dev_001.dll
python tools\silver_dev.py reload native\tab_hook\build\payloads\auratab_payload_dev_001.dll --loader manual

# 构建并切换（需要 MSVC build.ps1 可用）
python tools\silver_dev.py build-reload --tag dev
```

## 实现方式

1. `tools/silver_tab.py` / Aura 动作通过 `plans/silver_city/src/services/tab_hook_backend.py`
   绑定目标进程。真实客户端使用 [guard 启动流程](../ace_guard/README.md)：先注入
   guard 并等待其日志确认 Hook 已安装，再通过普通 `LoadLibraryW` 在 ACE 加载前把
   宿主 `auratab.dll` 注入进程。`tab_hook_backend.py` 只在管道不存在且允许注入时尝试运行期注入；
   已有早期桥接时直接连接。
2. 宿主创建独立管道线程并等待第一次查询，从自身目录加载默认 payload。Lua API 采用惰性初始化，
   优先读取模块导出，找不到时按内置代码模式扫描可执行节；先确定唯一 `lua_pcallk` 所属模块，
   再在同模块内解析 `luaL_loadbufferx`、`lua_tolstring`、`lua_settop`，避免第二个 Lua 副本造成
   `lua_tolstring` 双重命中。匹配失败时管道仍然可用，但业务请求返回 `available: false` 和
   `reason: "lua_runtime_unavailable"`。
3. 宿主在 `lua_pcallk` 入口安装 trampoline Hook。payload 通过 C ABI 提交 Lua 源码，
   宿主在游戏线程下一次进入该函数时执行并把原始结果返回给 payload；`SimulateClickTab`
   本身无返回值，payload 仍通过读取 `TabSelectIndex` 和标签条目判断选中状态。角色/镜头
   统一接口通过 `E` 探测通道发送生成的 Lua，只执行请求字段。
4. 控制器不发送系统键鼠消息，不调用 `SetForegroundWindow` / `SetCursorPos`，不激活
   窗口。请求通过 `\\.\pipe\aura_tab_bridge_<pid>` 同步返回；每次 `click-tab` 最多发出
   一次 Lua 调用，超时后不会重发。管道连接阶段的短暂失败会在客户端单独重试，请求内容
   不重发。

本 DLL 自身不处理 ACE 加载；ACE 用户态模块的启动期重定向由
[`native/ace_guard`](../ace_guard) 完成。完整链路见
[`docs/ace-hook-and-lua-bridge.md`](../../docs/ace-hook-and-lua-bridge.md)。

## 信息读取

通过同一个桥接读取角色位置、脚底位置、角色旋转/方向和镜头位置/旋转：

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python tools\silver_info.py status
& $python tools\silver_info.py pose
& $python tools\silver_info.py pose --fields character_location,camera_rotation
```

接口字段、单位和 Aura 任务见根目录 README 的“角色坐标与镜头姿态（统一接口）”。

### 通用工具栏

`plans/silver_city/src/services/tab_controller.py` 中的页面表把侦探指南映射到
`TabSelectIndex`，把通用工具栏映射到 `SelectIndex`。离线模拟控制器覆盖两种映射；
真实 Hook 的 Lua 脚本当前只定位侦探指南主面板。真实通用工具栏的父控制器由多个界面
动态持有，尚未在客户区内实测。

## 原始输入桥接

桥接只提供三条原语命令，不包含闭环控制、目标计算、时长保持或上层流程。协议版本为 `3`，`PING` 增加 `"input": true`。

| 命令 | 调用 |
| --- | --- |
| `LOOK <pitch> <yaw> <override> <timeout_ms>` | `InputSystem:SimulateLookInput(pitch, yaw, override ~= 0)` |
| `MOVE <right> <forward> <override> <timeout_ms>` | `InputSystem:SimulateMoveInput(right, forward, override ~= 0)` |
| `CLEAR <override> <timeout_ms>` | 两路分别写入 `0, 0` |

```text
LOOK 0.05 0.1 1 1500
MOVE 0 0.5 1 1500
CLEAR 1 1500
```

- `pitch/yaw/right/forward` 必须是 `[-1,1]` 内的有限数；`override` 为 `0` 或 `1`。
- `timeout_ms` 是等待游戏线程处理本请求的上限，不是输入持续时间；超出范围按现有桥接规则收敛到 `100–30000`。
- 一次命令只调用一次游戏方法。桥接不保存、不持续、不自动清零，也不把世界方向改成局部轴。
- 成功回执只表示游戏线程上的调用已经执行。是否真的产生移动或视角变化，由外部流程读取 pose 或画面确认。
- `CLEAR` 是同时清除两路的便捷命令；外部也可以分别发送 `LOOK 0 0 ...`、`MOVE 0 0 ...`。

成功回执示例：

```json
{"ok":true,"command":"look","applied":{"pitch":0.05,"yaw":0.1,"override":true},"elapsed_ms":3}
```

`CLEAR` 的 `applied` 返回 `look`、`move` 两组零值和 `override`。参数错误返回 `reason: "invalid_args"`；`InputSystem` 或方法不可用返回 `input_unavailable`；游戏线程调用异常、请求超时、连接忙或 Lua 运行时不可用会返回对应原因。超时后不会重发输入请求。

## 通用逻辑键输入

直接按 `ELogicKey` 名称调用游戏输入系统，不包含动作别名或业务映射。所有枚举键都走同一个入口：

| 命令 | 调用 |
| --- | --- |
| `KEY_CLICK <logic_key> [hold_ms] [timeout_ms]` | 以 `LK_*` 名称或数字调用 `Pressed`，等待 `hold_ms`，再调用 `Released` |
| `KEY_RELEASE <logic_key> [timeout_ms]` | 单独发送一次 `Released`，用于失败后的释放兜底 |

示例：

```text
KEY_CLICK LK_Key_Mouse0 60 1500
KEY_CLICK LK_Key_Q 80 1500
KEY_CLICK LK_Key_1 60 1500
KEY_CLICK LK_Key_PageDown 60 1500
KEY_RELEASE LK_Key_Mouse0 1500
```

- `logic_key` 接受 `UE.ELogicKey` 的枚举名（如 `LK_Key_Mouse0`、`LK_Key_Q`、`LK_Key_1`）或数字枚举值；是否存在由游戏 Lua 的 `UE.ELogicKey` 校验。
- 每次调用使用 `SimulateLogicKeyInput(key, 1, 1, false, Pressed)`，释放使用 `SimulateLogicKeyInput(key, 1, 1, true, Released)`，与游戏脚本中的按键调用方式一致。
- `hold_ms` 默认 `60`，范围收敛到 `0–10000`；`timeout_ms` 默认 `1500`，范围收敛到 `100–30000`。
- 一次 `KEY_CLICK` 在单个请求内保证成对按下和释放；释放失败会重试一次并返回 `released: false`。桥接不保存跨请求的按住状态。
- 回执中的 `pressed` / `released` 只表示调用已经执行；是否攻击、切人成功或被游戏状态过滤，需要外部读取角色、HUD 或战斗状态确认。
- `KEY_RELEASE` 不检查此前是否按下；它只是向游戏发送一次释放事件。

### 实机结果（1.0.0.26，大世界）

- `MOVE 0 0.5 1 2000` 单次设置后角色进入持续移动；`CLEAR` 后角色因减速短期滑行，随后稳定停止。本次从起点到停止约为 115.9 cm，位移方向与调用前 `camera_rotation.yaw` 的相机前向一致，镜头 yaw 不变。
- 游戏窗口位于前台时，`LOOK` 连续调用会累计转角。约 60 Hz 连续 18 次、每次 `0.2` 的测试分别得到 yaw `+1.2°`、pitch `+0.72°`；单次 yaw `0.2` 约 `+0.075°`。`CLEAR` 后镜头停止。
- 前台测试中，外部循环用正常层 `LOOK` 配合 pose 反馈停止：约 6.01 秒左转 60.07°，松手后静止到 60.57°，平均约 10.07°/s，pitch 不变。节拍和停止逻辑在外部，不属于桥接。
- 游戏窗口失焦时，`LOOK` 调用虽然返回 `ok`，但 yaw/pitch、`override` 0/1 四组调用都没有改变 `camera_rotation`；同一失焦状态下 `MOVE` 仍可驱动角色。当前客户端实测的视角控制要求游戏窗口处于前台。
- 前台限制的调用链、已测试入口和候选 native 入口见 [镜头控制入口调查](../../docs/research/camera-control-focus.md)。

## 一键持续绑定（管理员）

双击仓库根目录的 [`hook_silver_tab.cmd`](../../hook_silver_tab.cmd)，或在终端执行：

```powershell
# 自动请求管理员权限，构建缺失的 DLL，绑定唯一游戏客户端并保持驻留
.\hook_silver_tab.cmd

# 已经处于管理员终端时也可直接运行
powershell -NoProfile -ExecutionPolicy Bypass -File tools\hook_silver_tab.ps1
```

当前受 ACE 保护的客户端先通过 [`Start-SilverPalace-Guarded.cmd`](../../Start-SilverPalace-Guarded.cmd) 启动，guard 脚本会提前注入 `auratab.dll`；已有桥接时绑定脚本直接连接，缺少桥接时的普通运行期注入会受到后续模块加载保护拦截。

脚本行为：

- 没有管理员权限时通过 UAC 重新启动自身；
- DLL 缺失时构建 `native\tab_hook\build\auratab.dll`；
- 自动寻找唯一的 `SilverPalaceClient-Win64-Shipping.exe`（路径含
  `SilverPalace\Binaries\Win64`）；
- 注入并等待 `\\.\pipe\aura_tab_bridge_<pid>` 就绪；
- 每 2 秒做一次只读心跳，每 5 秒查询页面/选中状态，状态变化写日志；
- 游戏退出后继续等待，游戏重启后自动重新注入；
- 日志在 `logs\silver_tab_hook\attach_*.log`，按 `Ctrl+C` 停止监督脚本。
  脚本退出不会卸载 DLL；DLL 随游戏进程存活。游戏重启后的重新绑定依赖监督脚本保持运行。

常用参数（PowerShell）：

```powershell
# 指定 PID；-Once 绑定并报告一次后退出，DLL 留在目标进程里
powershell -NoProfile -ExecutionPolicy Bypass -File tools\hook_silver_tab.ps1 -TargetPid 12345 -Once

# 修改心跳/状态查询间隔
powershell -NoProfile -ExecutionPolicy Bypass -File tools\hook_silver_tab.ps1 -Interval 1 -StatusInterval 3

# 强制重建 DLL 后绑定
powershell -NoProfile -ExecutionPolicy Bypass -File tools\hook_silver_tab.ps1 -Rebuild
```

## 构建

依赖 Visual Studio 2022 x64 C++ 工具链和 Windows SDK。夹具自带 Lua 5.4.6 源码
（见 `third_party/lua`）。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1
```

产物：

- `build/auratab.dll`：常驻宿主，持有管道、Lua Hook 和负载加载器；
- `build/auratab_payload.dll`：默认业务负载（tag `dev`）；
- `build/auratab_payload_alt.dll`：热切换测试用的第二个负载（tag `alt`）；
- `build/auratab_abi2_probe.dll`：测试用负载，验证宿主 ABI v2 的游戏线程原生回调；
- `build/silver_tab_fixture.exe`：独立 Lua 5.4 夹具，带两个可见标签、可停用 Lua tick、
  可移除第 2 个条目，用于离线注入与超时验证；
- `build/silver_tab_fixture_pattern.exe`：不导出 Lua API 的同一夹具，用于验证代码模式
  解析路径（与游戏内的解析方式一致）。

宿主核心源码为 `src/auratab.cpp`（管道与控制命令）、`src/lua_bridge_core.cpp`（Lua
解析、Hook 和线程队列）、`src/payload_loader.cpp`（LoadLibrary/手动映射加载器）；
业务负载在 `src/auratab_payload.cpp`，共享 ABI 在 `src/payload_api.h`。

## 调用

默认使用注入 Hook，自动寻找唯一的
`SilverPalaceClient-Win64-Shipping.exe`（路径含 `SilverPalace\Binaries\Win64`）：

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python tools\silver_tab.py status
& $python tools\silver_tab.py tabs
& $python tools\silver_tab.py click-tab --index 2
```

指定已启动的客户端和 DLL：

```powershell
& $python tools\silver_tab.py --pid 12345 --dll native\tab_hook\build\auratab.dll status
```

离线模拟控制器，不需要游戏：

```powershell
& $python tools\silver_tab.py --backend mock status
& $python tools\silver_tab.py --backend mock click-tab --index 2
& $python tools\silver_tab.py --backend mock --mock-missing 2 click-tab --index 2
```

JSON 入口（`request --json` 在 PowerShell 5.1 下容易被引号影响，可用文件或标准输入）：

```powershell
& $python tools\silver_tab.py --backend mock request --json-file .\request.json
'{"command":"status"}' | & $python tools\silver_tab.py --backend mock request
```

请求对象格式：

```json
{"command": "status"}
{"command": "tabs"}
{"command": "click-tab", "index": 2}
```

Aura 任务已加入 `plans/silver_city/manifest.yaml`：

```powershell
$env:AURA_TAB_BACKEND = 'hook'       # 或 mock；也支持 AURA_TAB_PID / AURA_TAB_DLL / AURA_TAB_TIMEOUT_MS
& $python cli.py run silver_city tasks:silver_tab_status.yaml
& $python cli.py run silver_city tasks:silver_tab_tabs.yaml
& $python cli.py run silver_city tasks:silver_tab_click.yaml --inputs-file .\click.json
```

`click.json` 内容为 `{"index": 2}`。任务返回结果位于
`detail.final_result.user_data.tab` 中。

## 回执

查询返回：

- `version`：`1.0.0.25`
- `connection_state`：`connected` / `disconnected` / `unavailable`
- `current_page`、`method`、`selected_field`
- `tab_count`、`selected_index`、`available`
- `reason`、`detail`；`tabs` 命令额外返回 `tabs` 数组

切换回执固定包含：

`requested_index`、`before_index`、`after_index`、`invoked`、`event_triggered`、
`selection_changed`、`elapsed_ms`、`error_reason`、`detail`。

`event_triggered` 以“调用后选中项变为请求项且与调用前不同”作为可观测事件结果，
不代表读取了控件内部监听器；无法判断时为 `null`。超时且无法确定是否已被游戏线程取走时，
`invoked` 以及无法观测的索引字段为 `null`。`elapsed_ms` 覆盖从 Python 发出请求到收到
响应的整段等待。

调用前校验（在 Lua 游戏线程内、紧邻调用之前执行）：

- 页面/控制器/列表存在且未隐藏；
- `index` 为 1 起始整数且在 `[1, tab_count]` 内；
- 第 `index` 个条目存在且未明确报告隐藏；
- 当前选中项不等于 `index`（同项拒绝）。

拒绝原因包括 `same_item`、`out_of_range`、`entry_missing`、`entry_hidden`、
`guide_not_loaded`、`page_unavailable`、`timeout`、`invoke_error`。拒绝路径不会调用
`SimulateClickTab`。

## 测试与验证范围

```powershell
& $python -m unittest discover -s tests -p 'test_silver_tab_tool.py' -v
& $python -m unittest discover -s tests -p 'test_silver_tab_hook_native.py' -v
& $python -m unittest discover -s tests -p 'test_silver_reload_native.py' -v
```

已在独立夹具上验证：注入 `auratab.dll`、安装 Lua Hook、查询、从第 1 项切到第 2 项、
同项拒绝、越界拒绝、条目缺失拒绝、暂停游戏线程后超时且恢复后不补发；另验证了模块
不导出 Lua API 时的代码模式解析路径，以及监督脚本退出后注入桥仍留在目标进程中可用。

实机验证（2026-12-15，客户端 `1.0.0.26`）：通过 guard 启动流程提前注入成功，Lua API
解析并安装 Hook，`PING` 返回 `lua_ready: true`；`tools/silver_info.py` 读取全部六个角色/
镜头字段，以及按需字段选择和 Aura 任务调用均成功。Lua 解析先锁定唯一的 `lua_pcallk`
所属模块，解决了当前客户端中 `lua_tolstring` 双重命中的问题。`SimulateClickTab` 在侦探
指南页面的真实点击尚未在 `1.0.0.26` 上单独验收，仍以夹具覆盖为主。
