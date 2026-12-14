# Lua 5.4 Hook 与 SimulateClickTab 工具（注入 + Hook）

面向白银之城 PC `1.0.0.25` / `1.0.0.26` 的标签切换与 Lua 桥接工具。标签页面是侦探指南主面板
`UMG_DetectiveGuideUI_MainPanel_V2`；Python 侧同时定义了通用工具栏的
`SelectIndex` 字段映射。当前 1.0.0.26 客户端已实机验证 Lua Hook 和角色/镜头读取，
侦探指南标签点击仍以独立夹具验证为主。

真实客户端通过 [`native/ace_guard`](../ace_guard) 的启动流程使用本 DLL：guard 把
`ACE-Base64.dll` 重定向到空壳，并在同一启动窗口内提前注入本 DLL，再进入游戏。
普通运行期 `LoadLibraryW` 注入路径用于独立夹具和未经过该保护的环境。

## 实现方式

1. `tools/silver_tab.py` / Aura 动作通过 `plans/silver_city/src/services/tab_hook_backend.py`
   绑定目标进程。真实客户端使用 [guard 启动流程](../ace_guard/README.md)：guard
   重定向 ACE 加载后立即通过普通 `LoadLibraryW` 提前把 `auratab.dll` 注入进程。
   `tab_hook_backend.py` 只在管道不存在且允许注入时尝试运行期注入；已有早期桥接时直接连接。
2. DLL 创建独立管道线程并等待第一次查询，Lua API 采用惰性初始化。优先读取模块导出，
   找不到时按内置代码模式扫描可执行节；先确定唯一 `lua_pcallk` 所属模块，再在同模块内
   解析 `luaL_loadbufferx`、`lua_tolstring`、`lua_settop`，避免第二个 Lua 副本造成
   `lua_tolstring` 双重命中。匹配失败时管道仍然可用，但查询返回 `available: false` 和
   `reason: "lua_runtime_unavailable"`。
3. 在 `lua_pcallk` 入口安装 trampoline Hook。收到请求后，在游戏线程下一次进入该函数时
   执行 Lua。`SimulateClickTab` 本身无返回值，工具另行读取 `TabSelectIndex` 和标签条目
   判断选中状态。角色/镜头统一接口通过 `E` 探测通道发送生成的 Lua，只执行请求字段。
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

- `build/auratab.dll`：注入到目标进程的 Hook；
- `build/silver_tab_fixture.exe`：独立 Lua 5.4 夹具，带两个可见标签、可停用 Lua tick、
  可移除第 2 个条目，用于离线注入与超时验证；
- `build/silver_tab_fixture_pattern.exe`：不导出 Lua API 的同一夹具，用于验证代码模式
  解析路径（与游戏内的解析方式一致）。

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
```

已在独立夹具上验证：注入 `auratab.dll`、安装 Lua Hook、查询、从第 1 项切到第 2 项、
同项拒绝、越界拒绝、条目缺失拒绝、暂停游戏线程后超时且恢复后不补发；另验证了模块
不导出 Lua API 时的代码模式解析路径，以及监督脚本退出后注入桥仍留在目标进程中可用。

实机验证（2026-12-15，客户端 `1.0.0.26`）：通过 guard 启动流程提前注入成功，Lua API
解析并安装 Hook，`PING` 返回 `lua_ready: true`；`tools/silver_info.py` 读取全部六个角色/
镜头字段，以及按需字段选择和 Aura 任务调用均成功。Lua 解析先锁定唯一的 `lua_pcallk`
所属模块，解决了当前客户端中 `lua_tolstring` 双重命中的问题。`SimulateClickTab` 在侦探
指南页面的真实点击尚未在 `1.0.0.26` 上单独验收，仍以夹具覆盖为主。
