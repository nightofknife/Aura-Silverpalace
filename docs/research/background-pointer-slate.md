# 后台坐标点击与拖动的 Slate 指针方案

目标：不抢占前台、不移动系统鼠标，在游戏进程内按客户区坐标发送点击或拖动；同时让游戏读取“鼠标位置”的逻辑优先看到同一个虚拟指针位置。

## 结论

坐标输入从 **Slate 指针分发层**切入，不经过 Windows 窗口消息，也不使用 UMG 的 `OnClicked:Broadcast()` 模拟点击。

写入路径使用一个独立虚拟 Slate 用户，在游戏线程上直接调用：

- `FSlateApplication::Get().FindOrCreateVirtualUser(slot)`
- `FSlateUser::SetPointerPosition(pointerIndex, position)`
- `SWindow::GetHittestGrid().GetBubblePath(position, ...)`
- `FSlateApplication::RoutePointerDownEvent(path, pointerEvent)`
- `FSlateApplication::RoutePointerMoveEvent(path, pointerEvent, ...)`
- `FSlateApplication::RoutePointerUpEvent(path, pointerEvent)`

这套语义与仓库中已有的 [AuraPointer.cpp](../../native/silver_city/ue/AuraPointer/Source/AuraPointer/Private/AuraPointer.cpp) 一致；差别是发行版没有加载该 UE 插件，所以需要把同等逻辑放进注入的 native payload，并从游戏运行时的实际代码中定位引擎 API。

读取路径不能只靠 `FSlateUser`：标准控件通过事件参数拿到虚拟坐标，但主动查询平台鼠标位置的代码仍会看到真实鼠标。要统一，需要增加一个可开关的虚拟指针读取层，拦截以下读取点：

- `UWidgetBlueprintLibrary::GetMousePositionOnPlatform`
- `UWidgetBlueprintLibrary::GetMousePositionOnViewport`
- `USPInputHubSystem::GetActivePointInScreenSpace`
- 游戏内其它读取 Slate 平台光标或软件光标的 native getter

## 鼠标响应链路

```text
Windows 鼠标消息
  → FWindowsApplication / 窗口消息处理
  → FSlateApplication::OnMouseButtonDown / OnMouseButtonUp / OnMouseMove
  → FSlateApplication::ProcessMouseButtonDownEvent 等
  → SWindow 的 FHitTestGrid::GetBubblePath 计算 FWidgetPath
  → FSlateApplication::RoutePointerDownEvent
    FSlateApplication::RoutePointerMoveEvent
    FSlateApplication::RoutePointerUpEvent
  → SWidget::OnMouseButtonDown / OnMouseMove / OnMouseButtonUp
  → UMG Button/Slider/自定义控件
  → C++ 或 Lua 控制器回调
```

现有客户端中已经验证过前几段的具体限制：

- 直接 `PostMessage` / `SendMessage` 的 `WM_MOUSEMOVE` / `WM_LBUTTONDOWN` 没有通过真实 UI 点击和滑杆拖动验收。
- `AuraSilverPalace` 的窗口消息通道在 1.0.0.17 没有改变设置页，`window-unverified` 表示无法确认结果。
- 发行版没有 `AuraPointer` receiver，也不存在可用的 Slate 指针接收端。
- Poco 的 `Click` 没有产生实际页面变化。

因此，窗口消息层不是可靠的内部入口，UMG 语义回调也不能覆盖命中、捕获和拖动流程。

## 切入点和调用契约

### 写入：调用 Slate 路由 API

不需要 Hook 住游戏原有的鼠标处理函数来“转写”输入。应当在游戏线程上直接向 Slate 路由层注入虚拟指针事件：

1. 取得当前游戏视口 `SWindow` 和 `FHitTestGrid`。
2. 使用保留的虚拟用户，把客户区像素点转换成窗口在屏幕空间中的像素中心坐标。
3. 用 `GetBubblePath` 得到真实命中路径；检查窗口、弹窗、捕获和拖放状态。
4. 构造 `FPointerEvent`，写入用户编号、指针编号、当前/上次位置、按下的 `FKey`、本次事件对应的鼠标键。
5. 调用 `RoutePointerDownEvent`、`RoutePointerMoveEvent`、`RoutePointerUpEvent`。
6. 拖动时在起终点之间按时间插值；有指针捕获时按捕获控件重建路径，结束时释放捕获并取消拖放。

AuraPointer 中的关键行为可直接复用：

- 每个虚拟用户使用固定指针编号；游戏线程执行和并发重入检查。
- 检查 `GetActiveModalWindow()`，处于其它模态窗口时阻止注入。
- 检查 `SWindow`、`GetNativeWindow`、OS 窗口句柄和 `GetClientRectInScreen`。
- 记录 `User->HasCapture`、`User->IsDragDropping`、`User->GetPointerCaptor`。
- 对已捕获的 Slider，使用 `GeneratePathToWidgetUnchecked` 把后续移动送到捕获控件。
- 只更新虚拟用户的 `SetPointerPosition`，不改变真实用户的指针。

这里的“接口”是 Slate 的 `RoutePointer*` 调用界面，而不是 Windows 消息钩子。宿主现有的 `lua_pcallk` 只是游戏线程调度点；payload 通过宿主 ABI 在这个线程上执行 native 回调。ABI v2 已加入该能力。

### 为什么不在 `OnMouseButtonDown` 层 Hook

- `OnMouseButtonDown` 及更上层会依赖真实焦点、真实光标或平台鼠标状态。
- 从这里转写窗口消息，仍要解决焦点、`GetCursorPos`、坐标转换和平台激活状态，等于重写 Slate 的命中流程。
- 在 `OnClicked:Broadcast` 或 Lua 控制器层切入会跳过遮挡、命中、按下/释放、捕获、Hover 和拖动状态，只适用于少量明确的语义按钮，不能作为通用坐标输入。

### 发行版中定位引擎 API

发行版没有导出 `FSlateApplication` 等引擎符号；`AuraPointer` 是工程插件，未出现在客户端的模块加载列表中。好在游戏主模块中发现了游戏自身的 native 调试字符串：

```text
[CMRB|SkewProxy] Down RoutePointerDownEvent(full) handled=...
[CMRB|SkewProxy] Up RoutePointerUpEvent(full) handled=...
[CMRB|SkewProxy|MoveDirect] ...
GetBubblePath empty ...
```

这证明当前客户端内部存在调用 `RoutePointerDownEvent` / `RoutePointerUpEvent` / `RoutePointerMoveEvent` / `GetBubblePath` 的 native 代码，也为运行期定位和特征码提取提供了唯一字符串锚点。

落地步骤：

1. 在实机进程完成初始化后 dump 已解包的模块。
2. 从上述调试字符串定位交叉引用，回溯到 Slate 路由函数和窗口/命中网格访问函数。
3. 结合 UE 5.4 的类型布局恢复 `FSlateApplication`、`FSlateUser`、`SWindow`、`FHitTestGrid`、`FPointerEvent` 的调用 ABI。
4. 把地址解析做成带版本检查和特征校验的 resolver；版本不匹配时返回结构化错误，不尝试猜测地址。
5. 先运行只读 `GetBubblePath` 探针，确认坐标到控件路径正确，再启用 Down/Move/Up 和拖动。

`FPointerEvent` 构造参数从 AuraPointer 的调用点可知大致为：

```text
UserIndex, PointerIndex, CurrentPosition, LastPosition,
PressedKeys, EffectingButton, WheelDelta, FModifierKeysState
```

具体类型布局需要按当前客户端的引擎版本和编译结果核对。AuraPointer 的二进制本身不能直接加载，只能作为语义参考。

## 输入格式

客户端坐标统一为游戏客户区的物理像素，和截图坐标一致；内部再按 `SWindow` 客户区矩形映射到 Slate 的屏幕空间坐标。

```text
POINTER_CLICK <x> <y> [left|right|middle] [hold_ms] [timeout_ms]
POINTER_DRAG <x1> <y1> <x2> <y2> [left|right|middle] [duration_ms] [timeout_ms]
```

示例：

```text
POINTER_CLICK 640 360 left 60 1500
POINTER_DRAG 1207 251 1186 251 left 450 1500
```

语义：

- `POINTER_CLICK`：在目标点发送 Move、Down、等待 `hold_ms`、Up。
- `POINTER_DRAG`：在起点发送 Move、Down，按 `duration_ms` 插值发送多个 Move，最后在终点 Up。
- 坐标超出客户区、窗口不可用、存在其它模态窗口或指针状态无法确认时返回错误，不发送输入。
- 不是前台操作：不调用 `SetForegroundWindow`、`SetCursorPos`、`SendInput`，不移动真实鼠标；虚拟用户事件不依赖前台焦点。
- 命令内部保证释放和取消；释放失败时返回明确状态。热重载发生时不会出现未完成的跨请求按住状态，因为点击和拖动都在一个请求内收尾。
- 返回值包含命中路径摘要、Down/Move/Up 的 handled 标志、捕获和释放状态；是否真的改变 UI 还需要通过下一帧或 UI 读取确认。

## 统一读取虚拟指针

### 现状

事件型读取已经统一：`RoutePointer*` 传入的 `FPointerEvent` 使用虚拟坐标，`UKismetInputLibrary::PointerEvent_GetScreenSpacePosition` 等读事件坐标的路径会自然得到虚拟位置，不受真实鼠标影响。

但直接查询全局鼠标位置的读取不会自动切换。当前脚本字节码中可以看到这些读取点：

| 读取入口 | 可见调用位置 | 说明 |
| --- | --- | --- |
| `UWidgetBlueprintLibrary.GetMousePositionOnPlatform` | `c_UMG_BookDecryption_Content` | 返回平台鼠标位置 |
| `UWidgetBlueprintLibrary.GetMousePositionOnViewport` | `c_UMG_DetectCaseMain`、`c_UMG_Lockpick_Main`、`s_BW_IIUI_CaseInspectInput`、`s_BW_IIUI_ToolSystem` | 返回视口坐标，涉及 DPI 和视口缩放 |
| `InputSystem:GetActivePointInScreenSpace` | `c_UMG_Roulette_Main`、`gs_Trigger_ActivePointMove` 等 | 转发到 native `USPInputHubSystem::GetActivePointInScreenSpace` |
| `s_CSM_CI_CaseInspectSystem.GetCursorPos` | 案件调查系统 | 转发到当前调查实例，最终仍可能读取平台位置 |
| 自定义控件/`UIUtil` 路径 | 多个 UMG 控制器 | 需要按实际页面核对 |

### 方案

建立 payload 内的虚拟指针状态：

```text
virtual_active
client_x, client_y
desktop_x, desktop_y
viewport_x, viewport_y
last_update_ms
```

当虚拟指针模式启用时：

1. `POINTER_CLICK` / `POINTER_DRAG` / 后续的 `POINTER_MOVE` 更新虚拟位置。
2. 事件路由使用同一份虚拟位置。
3. 对 Slate 平台光标 getter、`UWidgetBlueprintLibrary` 的两个读取函数、`USPInputHubSystem::GetActivePointInScreenSpace` 增加可切换的拦截层，返回虚拟位置。
4. `GetMousePositionOnViewport` 一类函数要按当前视口几何、DPI 和缩放返回视口空间坐标，不能直接把客户区像素当返回值。
5. 对 `s_CSM_CI_CaseInspectSystem.GetCursorPos` 这类 Lua 包装，先确认底层 native getter；如果只是读取 Slate/平台位置，底层拦截即可覆盖。
6. 真实鼠标模式保持原行为；虚拟模式通过明确的 `POINTER_MODE` 或指针会话开关切换，避免手动操作和自动化互相污染。

Hook 的选择顺序：

1. 优先拦截上述高层读取函数或它们调用的平台 getter。这些入口数量有限，影响范围可控。
2. 只有在确认某个 native 路径绕过高层入口、直接调用 Win32 `GetCursorPos` 时，才做进程内的定向 Hook；不对整个系统做全局鼠标 API Hook。
3. 对 `USPInputHubSystem::GetActivePointInScreenSpace` 这类 UObject UFunction，需要评估是修改 UFunction 的 native 函数入口，还是 Hook 其底层光标来源；两种方式都以实际可定位性为准。

这条读取统一链路依赖更多引擎地址，建议在写入路径和命中探针稳定后单独实现，按页面逐项验证，不与其他功能混在同一次改动里。

## 宿主 ABI v2

宿主 ABI 已升级到 2（host 和 payload 版本都是 2），新增：

```c
int run_on_game_thread(
    void* context,
    int32_t (__cdecl* callback)(void* user),
    void* user,
    uint32_t timeout_ms,
    int32_t* callback_result);
```

- 回调在游戏线程上执行，复用现有的 `lua_pcallk` 队列。
- 返回值通过 `callback_result` 原样返回；状态码区分完成、未开始超时、已取走但超时、忙、未就绪和内部错误。
- `LuaBridgeRunNative`、`LuaBridgeRun` 共享任务槽和超时状态机。
- 测试负载 [native_callback_payload.cpp](../../native/tab_hook/tests/native_callback_payload.cpp) 和 [test_host_abi2_native.py](../../tests/test_host_abi2_native.py) 覆盖了回调在夹具 Lua 线程上执行和返回值传递。
- 回调由 payload 自己拥有参数生命周期；若返回“已取走但超时”，回调可能稍后执行，不能提前释放参数。
- 拖动中间事件通过 payload 线程按时间步进，每一步用 `run_on_game_thread` 排队。如果实机发现 `lua_pcallk` 频率不足以支撑拖动节奏，再考虑在宿主增加高频游戏线程 tick 入口；这不会改变上层坐标接口。

## 实施顺序与验证

1. 保持 [AuraPointer.cpp](../../native/silver_city/ue/AuraPointer/Source/AuraPointer/Private/AuraPointer.cpp) 的语义作为参考，完成游戏客户端运行时地址定位。
2. 只读 `GetBubblePath` 探针：传客户区坐标，返回窗口、路径深度、控件类型和 blocking 状态。
3. 启用虚拟用户 Down/Up/Move；先验证后台按钮点击、空白区域点击、列表和弹窗。
4. 启用拖动、捕获和取消；验证滑杆、滚动区域和自定义拖拽。
5. 逐个接入虚拟读取 Hook，重点验证 `BookDecryption`、`DetectCase`、`Lockpick`、`CaseInspect`、`Roulette` 和 `ActivePointMove` 相关页面。
6. 每次点击/拖动后用画面或通用控件树确认响应；`handled=true` 不等于业务状态已经变化。

主要未决项：

- TenProtect 壳下引擎函数的运行期地址和类型布局需要一次实机 dump。
- 部分自定义控件直接读取 OS 光标或使用软件光标，可能不走上述高层入口。
- `lua_pcallk` Hook 的执行频率是否足够支持按 16–30 ms 间隔发送拖动移动事件。
- 虚拟指针读取模式与真实鼠标操作的切换边界、失效时间和清理行为。

## 2026-12-15 交接状态

已完成并提交的成果：

- 通用战斗逻辑键：`KEY_CLICK` / `KEY_RELEASE`，接受任意 `ELogicKey` 名称或数字值，没有动作别名。
- 宿主 ABI v2：`run_on_game_thread` 游戏线程 native 回调，以及对应的测试负载和夹具测试。
- 测试夹具新增 `UE.ELogicKey`、`ESPInputTriggerType` 和 `SimulateLogicKeyInput` 记录。
- 原生指针方案的接口、读取统一方案和客户端定位线索记录在本文件。
- 本机尚未完成的工作：`POINTER_CLICK`、`POINTER_DRAG`、虚拟用户写入模块、引擎地址 resolver、虚拟指针读取 Hook 和只读 `GetBubblePath` 实机探针。

另一台机器进行实机回查时的顺序：

1. 用当前 `native/tab_hook/build.ps1` 构建宿主和 payload，确认 host/payload ABI 都是 2。
2. 走官方 Launcher 正常启动客户端，并在 ACE 加载前注入 guard 和 `auratab.dll`。本机通过 `SilverPalace\SilverPalaceClient.exe` 直接启动时游戏进程退出，未完成内存采集；直接启动路径不作为本方案的验证入口。
3. 进入可显示的 UI 页面后，在游戏进程内 dump 已解包的 `SilverPalaceClient-Win64-Shipping.exe` 主模块，并保存公开结构/版本信息。
4. 从 `[CMRB|SkewProxy]` 调试字符串交叉引用定位 `RoutePointerDownEvent` / `RoutePointerMoveEvent` / `RoutePointerUpEvent` / `GetBubblePath`，记录函数地址、调用约定和必要的类型布局。
5. 先只读命中探针，覆盖窗口客户区换算、模态窗口和控件路径；命中正确后再启用虚拟用户 Down/Move/Up。
6. 写出实际地址/签名数据后再接入 `POINTER_CLICK` 和 `POINTER_DRAG`，最后补虚拟指针读取 Hook。

本次实机尝试没有产出可复用的客户端地址；不要把上面的目标函数名称当作已验证的偏移。
