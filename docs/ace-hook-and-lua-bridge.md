# 白银之城 ACE 守卫与 Lua Hook 方案

2026-12-15 实测，当前客户端版本 `1.0.0.26`。这套方案只在游戏进程运行期重定向 ACE 用户态模块的加载，不替换、不修改游戏目录里的 `ACE-Base64.dll` 和其他 ACE 文件。

## 结果概览

- 启动器仍然校验磁盘上的原版 ACE 文件，磁盘文件保持原样。
- `ace_guard.dll` 在游戏进程刚启动时注入，Hook `kernelbase!LoadLibraryExW`，把 `ACE-Base64.dll` 加载重定向到工作区空壳。
- 空壳导出与原名一致，`InitAceClient0` 返回可用的客户端对象指针；游戏进入标题页并进入主世界。
- `auratab.dll` 在 guard Hook 确认后、ACE 加载前提前注入，Hook Lua 5.4 的 `lua_pcallk`。
- 通过 Lua Hook 已验证角色位置、脚底位置、角色旋转、角色方向、镜头位置和镜头旋转的实时读取。
- 原始输入桥接 `LOOK` / `MOVE` / `CLEAR` 已在大世界实测：`MOVE` 可驱动角色；游戏窗口位于前台时 `LOOK` 可累计转动镜头。
- 统一信息接口和 Aura 任务均已接入，111 个测试和 31 个子测试通过。

## 启动与注入链

真实客户端上的顺序如下，入口是仓库根目录的 [`Start-SilverPalace-Guarded.cmd`](../Start-SilverPalace-Guarded.cmd)：

1. 启动官方启动器。
2. [`native/ace_guard/guarded_launch.ps1`](../native/ace_guard/guarded_launch.ps1) 等待 `SilverPalaceClient-Win64-Shipping.exe` 出现，发现进程后立即注入 `build/ace_guard.dll`。
3. guard 的初始化线程安装 `kernelbase!LoadLibraryExW` 行内 Hook。请求文件名是 `ACE-Base64.dll` 时改加载 guard 同目录空壳；其他 DLL 原样放行。
4. 启动脚本等待 guard 日志确认 `hook installed`，然后再注入 `native/tab_hook/build/auratab.dll`，这一步仍发生在 ACE 加载和后续模块加载保护生效之前。`-SkipTabHook` 可以跳过，`-TabHookDll` 可以指定其他路径。并发注入 tab bridge 曾使 guard 在暂停目标线程时失败，所以必须先确认 guard Hook。当前 `auratab.dll` 是常驻宿主，注入后会从同目录加载 `auratab_payload.dll` 作为默认业务负载。
5. 游戏运行期请求加载原路径的 `ACE-Base64.dll` 时，请求被重定向到工作区空壳；真实 ACE 用户态模块不会进入进程。
6. 空壳初始化后，游戏正常加载界面并进入主世界。guard 日志位于 `%PUBLIC%\aura_ace_guard.log`，空壳日志位于 `%PUBLIC%\aura_ace_stub.log`。

现实约束是注入必须发生在游戏进程启动早期。游戏已经运行后再尝试普通 `LoadLibraryW` 注入，后续模块加载保护会拒绝未签名模块，返回 `LoadLibraryW = 0xFFFFFFFF`，`auratab.dll` 不会进入模块列表。

## Lua Hook

[`native/tab_hook/src/auratab.cpp`](../native/tab_hook/src/auratab.cpp) 被注入后先创建 `\\.\pipe\aura_tab_bridge_<pid>`，并等待第一次实际查询。Lua Hook 采用惰性初始化，首次查询时才执行：

1. 优先从已加载模块的导出解析 `lua_pcallk`、`luaL_loadbufferx`、`lua_tolstring`、`lua_settop`。
2. 导出不存在时，按内置代码模式匹配可执行节。
3. 先用唯一的 `lua_pcallk` 命中确定宿主模块，后续函数只在该模块内解析。当前客户端的主程序会静态链接 Lua，另一个游戏 DLL 也带有部分相同序言的函数，不限定模块时会出现 `lua_tolstring` 双重命中。
4. 在 `lua_pcallk` 入口安装 trampoline Hook。请求队列由 DLL 的管道线程写入；游戏线程下一次进入 `lua_pcallk` 时，Hook 取走请求并执行一段 Lua 脚本。

当前管道命令：

| 命令 | 用途 |
| --- | --- |
| `PING <ms>` | 只读心跳，返回 `bridge`、`pid`、`protocol`（3）、`eval`、`input`、`lua_ready` |
| `Q <ms>` | 查询侦探指南页面标签状态 |
| `T <ms>` | 查询标签条目及可见状态 |
| `C <index> <ms>` | 单次调用 `SimulateClickTab`，超时不重发 |
| `E <ms> <lua>` | 在游戏线程执行一段受控的 Lua 探测脚本；角色/镜头接口通过它工作 |
| `LOOK <pitch> <yaw> <override> <timeout_ms>` | 调用 `InputSystem:SimulateLookInput(pitch, yaw, override)` |
| `MOVE <right> <forward> <override> <timeout_ms>` | 调用 `InputSystem:SimulateMoveInput(right, forward, override)` |
| `CLEAR <override> <timeout_ms>` | 移动和视角两路输入都写入零 |
| `KEY_CLICK <logic_key> [hold_ms] [timeout_ms]` | 通用逻辑键：按下、保持、释放 |
| `KEY_RELEASE <logic_key> [timeout_ms]` | 通用逻辑键：单独发送释放 |

`LOOK`、`MOVE`、`CLEAR` 是原始输入原语：轴向值必须是 `[-1, 1]` 内的有限数，`override` 只能是 `0` 或 `1`，`timeout_ms` 是等待游戏线程处理本请求的上限，不是输入保持时间。它们不计算目标、不保存时长、不自动清零，也不在失去客户端后补发；是否需要持续重发或停止由外部调用方决定。成功只表示游戏线程上的调用已经执行，是否产生真实移动或镜头变化由外部读取 pose 或画面确认。

`KEY_CLICK` / `KEY_RELEASE` 接受任意 `UE.ELogicKey` 枚举名或数字值，不包含业务动作别名。`KEY_CLICK` 通过 `SimulateLogicKeyInput(key, 1, 1, false, Pressed)` 按下，经过 `hold_ms` 后用 `override=true, Released` 释放，在一个请求内收尾；`hold_ms` 默认 60、`timeout_ms` 默认 1500。成功只表示逻辑键事件已发送，具体攻击、切人、技能是否生效和是否被世界状态过滤由游戏本身决定。

命名管道在同一时间进程只服务一个请求；每个请求都是同步返回。管道在每次请求后短暂断开重连，客户端只对“打开连接”阶段做 1 秒重试，请求内容、click 调用和原始输入调用本身不会重发。

## 常驻宿主与热重载负载

开发版将 `native/tab_hook` 分成两层：

- `auratab.dll` 是常驻宿主，负责命名管道、唯一的 `lua_pcallk` Hook、游戏线程队列、超时控制和 payload 加载。管道名和控制命令 `PING` 保持兼容，另提供 `STATUS` 与 `RELOAD`。
- `auratab_payload.dll` 负责 `Q`/`T`/`C`/`E`/`LOOK`/`MOVE`/`CLEAR`/`KEY_CLICK`/`KEY_RELEASE` 的参数校验、Lua 模板和 JSON 回执。负载通过宿主的 C ABI `run_lua` 在游戏线程执行 Lua，不自行安装 Hook，也不创建常驻线程。
- 当前 host/payload ABI 版本为 2。宿主 API 增加 `run_on_game_thread(callback, user, timeout_ms)`；该回调复用 `lua_pcallk` 游戏线程队列，供后续原生指针模块调用 Slate，回调返回值通过 `callback_result` 原样返回。
- 后台坐标点击/拖动采用 Slate 虚拟指针路由，接口与读取统一方案见 [后台坐标点击与拖动的 Slate 指针方案](research/background-pointer-slate.md)。当前已完成 ABI v2 和接口调研，`POINTER_CLICK`/`POINTER_DRAG` 尚未接入。

`RELOAD [auto|loadlibrary|manual] <payload-path>` 会加载新文件、校验 ABI 和导出、调用其初始化；初始化成功后切换 active payload，失败则保留旧负载。默认 `auto` 先尝试 `LoadLibraryW`，失败后用宿主内置的手动 PE 映射回退（包含重定位、导入解析、TLS 和异常表注册）。旧负载为避免回调残留保持映射到进程退出，每次开发构建应使用唯一文件名。

```powershell
# 单独构建带时间戳的 payload（需要源码目录的 MSVC build.ps1）
powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1 `
    -PayloadOut native\tab_hook\build\payloads\auratab_payload_dev_001.dll -PayloadTag dev_001
python tools\silver_dev.py status
python tools\silver_dev.py reload native\tab_hook\build\payloads\auratab_payload_dev_001.dll
python tools\silver_dev.py build-reload --tag dev
```

默认负载从宿主 DLL 所在目录的 `auratab_payload.dll` 加载，可用环境变量 `AURA_TAB_PAYLOAD` 覆盖路径，用 `AURA_TAB_LOADER=auto|loadlibrary|manual` 指定初始加载器。现有 Python 客户端、CLI 和 Aura 任务仍连接同一个管道，切换 payload 不会改变调用协议。

## 角色与镜头信息接口

[`tools/silver_info.py`](../tools/silver_info.py) 和 Aura 任务 `silver_info_pose` 封装了 Lua 读取。它连接已经提前注入的桥接，不再在游戏运行后期注入。

- 默认读取全部字段，`fields` 可按需选择。
- 生成 Lua 脚本时只调用请求字段对应的游戏方法。
- 每个字段分别返回可用性、数值、单位、坐标/姿态基准、原因和详情。
- 字段与单位：

| 字段 | 内容 | 单位 / 基准 |
| --- | --- | --- |
| `character_location` | 角色位置（胶囊中心） | `cm` / `character_capsule_center` |
| `feet_location` | 脚底位置 | `cm` / `feet` |
| `character_rotation` | 角色 `pitch/yaw/roll` | `deg` |
| `character_direction` | 角色前向单位向量 | `unit_vector` |
| `camera_location` | 镜头位置 | `cm` |
| `camera_rotation` | 镜头 `pitch/yaw/roll` | `deg` |

命令行示例：

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python tools\silver_info.py status
& $python tools\silver_info.py pose
& $python tools\silver_info.py pose --fields character_location,camera_rotation
```

更完整的接口说明见根目录 [README.md](../README.md) 的“角色坐标与镜头姿态（统一接口）”章节。

## 本地构建

构建产物被 `.gitignore` 排除，新检出后先按顺序构建：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_stub\build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_guard\build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File native\inject\build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1
.\.venv\Scripts\python.exe -m pip install -r requirements\runtime.txt
```

构建需要 Visual Studio 2022 x64 C++ 工具链和 Windows SDK。构建产出包含宿主
`build\auratab.dll`、默认负载 `build\auratab_payload.dll`、热切换测试负载
`build\auratab_payload_alt.dll`，以及两个 Lua 夹具。之后运行
`Start-SilverPalace-Guarded.cmd`，在启动器里点击“开始游戏”，进入主世界后用
`tools\silver_info.py` 读取。运行测试：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## 相关文件

| 路径 | 作用 |
| --- | --- |
| [`Start-SilverPalace-Guarded.cmd`](../Start-SilverPalace-Guarded.cmd) | guard 启动入口 |
| [`native/ace_guard`](../native/ace_guard) | 早期注入 guard、重定向 ACE 加载、启动脚本 |
| [`native/ace_stub`](../native/ace_stub) | 与 ACE 导出兼容的空壳 |
| [`native/inject`](../native/inject) | 注入器和远程线程探针 |
| [`native/tab_hook`](../native/tab_hook) | `auratab.dll` 常驻宿主、`auratab_payload.cpp` 业务负载、Lua API 解析、Hook、命名管道、热切换加载器和夹具 |
| [`tools/silver_dev.py`](../tools/silver_dev.py) | 宿主状态查询、payload 切换和构建后热重载 CLI |
| [`plans/silver_city/src/services/info_controller.py`](../plans/silver_city/src/services/info_controller.py) | 统一信息接口、字段校验和模拟后端 |
| [`plans/silver_city/src/services/info_hook_backend.py`](../plans/silver_city/src/services/info_hook_backend.py) | 通过桥接的 Lua 通道读取角色/镜头数据 |
| [`tools/silver_info.py`](../tools/silver_info.py) | 统一 CLI |
| [`tools/silver_lua_eval.py`](../tools/silver_lua_eval.py) | 开发期 Lua 探测助手 |
| [`plans/silver_city/src/actions/info_actions.py`](../plans/silver_city/src/actions/info_actions.py) | Aura 动作入口 |
| [`plans/silver_city/tasks/silver_info_pose.yaml`](../plans/silver_city/tasks/silver_info_pose.yaml) | Aura 按需查询任务 |

## 已知限制

- 启动顺序必须在 guard 安装前完成早期注入；游戏已经运行起来后，普通运行期 DLL 注入路径不再可用。
- 启动器或游戏更新后，需要重新确认 ACE 加载路径、导出表以及 Lua 函数匹配结果。
- `aurainject` 会把某些 HMODULE 的低 32 位误判成线程异常，打印 `loader thread faulted`。真实成功与否以模块列表、管道心跳和 guard 日志为准。
- 本日实机验证覆盖了 Lua Hook 安装、角色/镜头字段读取、原始角色移动和前台视角控制；`SimulateClickTab` 的标签点击仍以独立 Lua 夹具为主，真实侦探指南页面的点击需要单独验收。
- 当前客户端上 `MOVE` 可在游戏窗口失焦时驱动角色；`LOOK` 仅在游戏窗口位于前台时改变镜头，失焦调用返回成功但没有视角效果。需要后台视角控制时，当前桥接还没有可用入口；调用链、实测结果和候选 native 入口见 [镜头控制入口调查](research/camera-control-focus.md)。
- `MOVE` 清除后角色会因正常减速短暂滑行，随后停止；流程需要先读取稳定后的角色位置再判断最终位移。
- 仓库不提交容器密钥、密钥库、ACE 内存扫描输出、ACE 原文件备份或构建产物。
