# 白银之城 PC 键鼠输入路径与接入点

2026-12-13 · WindowsClient Shipping · UE 5.4.1 · 客户端 1.0.0.17

后续对登录、静音和滑杆提交路径的核对，以及同权限下的后台坐标测试，见[实机复查与游戏侧接入条件](pointer-integration.md)。

**设置页切换、任意控件点击和角色控制要分别处理。** 游戏脚本里能确认控件事件、界面逻辑键和角色输入中心三套处理路径。对现有发行版，Aura 已经能从窗口外发特定按键、调用一部分可访问按钮。没有验证出让外部进程直接调用游戏 Lua 控制器、原生输入中心或任意坐标点击的公开接口。

| 需求 | 游戏内部处理位置 | 当前 Aura 能做到的事 |
| --- | --- | --- |
| 登录设置齿轮 | 登录控制器的按钮事件，随后打开设置面板 | 在启用 UE 无障碍的会话里用 MSAA 单点调用，成功后检查设置标题 |
| 设置页 Q/E | PC 通用标签控制器，随后更新选中项和页面 | 直接给游戏 HWND 投递按键，完全遮挡下已验证 |
| 任意按钮 | Slate 命中路径，或对已解析的按钮分发语义事件 | 可访问按钮和手柄焦点覆盖一部分。普通消息没有通过坐标点击验收 |
| 音量、画质 | 自定义滑条、下拉框各有独立的数值与提交回调 | 手柄方向键、LT/RT、A/B 已验证。设置值须回读 |
| 角色移动、视角 | 游戏的 `USPInputHubSystem` 与输入状态表 | 脚本中存在实际转发调用。未建立外部通道，也未做大世界实测 |

## 1. 证据范围

下文标注的 **实机** 指本机程序和窗口状态、WGC 画面或之前的已记录对照。**脚本** 指从 Lua 5.4 字节码中核对了字段访问、函数调用和行号。**配置** 指归档中的输入表、类名和控件元数据。**引擎参考** 指 Epic 已公开的通用流程。**推断** 是这些证据之间尚缺少原生调用栈的部分。

实际目标是 `D:\game\SilverPalaceLauncherCN\Silver Palace\SilverPalace\Binaries\Win64\SilverPalaceClient-Win64-Shipping.exe`，窗口类为 `UnrealWindow`。检查时未发现该窗口的 Win32 子窗口。最外层 `Launcher.exe` 是启动器，不参与本次消息投递。引擎版本和构建类型来自本机崩溃元数据，版本号来自 `SilverPalace/Saved/Version/Version.txt`，基础包版本为 1.0.0.0。

- 在 `Content/Paks` 及三个本地下载目录共检查 574 个 PAK 文件，含同名副本。主索引有 59 个非空、47 个空索引通过校验，另有 468 个未通过，含一个 UI 包。这些未通过的包不参与判断。数字不包含 UCAS、UTOC。
- `ScriptRelease` 基础包有 7,293 个 `.luac` 条目。合并已验证的脚本补丁后有 7,300 个文件名。限定输入相关符号搜索范围，排除无关数据处理模块后读取 7,245 个脚本。没有执行游戏脚本、修改游戏包或改动游戏配置。
- 第 1 号补丁中的输入管理器与基础包存在差异。第 5 号脚本包与另一个第 8 号启动包里的两个设置控制器逐字节相同。第 8 号启动配置中 PC 标签和设置页的五组控件扩展数据与基础包一致。同名副本的静态比较不能证明某一帧实际挂载的是哪条路径。
- [核对数据](input-observations.json)记录 28 个模块的文件指纹、85 个选定的直接调用位置、按键配置、控件类型和窗口对照数据。行号来自字节码保留的 Lua 行信息。调用位置只表示脚本中确有这条指令，条件分支可能不执行，动态分派的最终接收者可能在 C++。读取方法参照 [Lua 5.4 文件读取实现](https://www.lua.org/source/5.4/lundump.c.html)和[指令定义](https://www.lua.org/source/5.4/lopcodes.h.html)。未保存解密密钥、脚本正文或完整界面树。

## 2. 从 Windows 到游戏

下面的图把公开引擎路径与本机脚本拼接起来。虚线表示未在本客户端取得原生调用栈的交界处。不同模式可以提前消费事件，不保证每次都经过所有节点。

```mermaid
flowchart TD
    W["Windows 键盘、鼠标和原始输入"] --> M["UE WindowsApplication 消息分发"]
    M --> S["Slate 输入预处理、焦点、捕获和命中"]
    S --> K["键盘焦点路径"]
    S --> P["指针事件路径"]
    S --> V["游戏视口与玩家输入"]
    K -.-> U["SPUIInputManager 和 ViewModel"]
    P -.-> C["UMG / SPButton / SPSlider / SPComboBox"]
    U --> Q["按控制器 ID 分发逻辑键"]
    C --> E["控件委托和控件专用事件"]
    Q --> T["设置标签选择和页面更新"]
    E --> T
    E --> A["音量或画质的变化、提交"]
    V -.-> H["USPInputHubSystem 和输入状态过滤"]
    H --> L["原生动作或 Lua 回调"]
    R["Aura 窗口按键"] --> M
    B["Aura 可访问按钮"] -.-> C
    D["Poco 读取可见控件"] --> O["候选位置和页面线索"]
```

### 2.1 系统消息和 Slate

**引擎参考。** Epic 公开的 [UE 5.4 鼠标调用栈](https://issues.unrealengine.com/issue/UE-214741)和[键盘调用栈](https://issues.unrealengine.com/issue/UE-231640)给出了两个可核对的入口。通常由引擎帧循环泵送 Windows 消息，经过 `FWindowsApplication::AppWndProc`、`ProcessMessage`、`DeferMessage`、`ProcessDeferredMessage`。是否延后处理取决于具体消息与执行环境。

| 输入 | 典型路径 | 容易误判的地方 |
| --- | --- | --- |
| 键盘 | `WM_KEYDOWN/UP` → `FSlateApplication::OnKeyDown/Up` → 键事件预处理和焦点路径 → 控件或视口 | 窗口收到键值不保证操作系统按键状态改变。字符、组合输入和 IME 另有流程 |
| 鼠标按钮 | 客户区位置 → 屏幕空间的指针事件 → `ProcessMouseButtonDownEvent` → 捕获路径或命中测试 → `RoutePointerDownEvent`，随后处理抬起 | 窗口收到按下、Slate 找到控件、对应按钮提交 Click 是三个独立判据 |
| 鼠标移动与滚轮 | 光标位置、悬停路径、滚轮或移动事件 → UI 或视口 | Windows 按钮消息通常使用客户区坐标，滚轮消息使用屏幕坐标。仅投递移动消息不保证平台光标真的改变 |
| 高精度鼠标 | `WM_INPUT` 等设备数据 → 相对位移 → 视口或游戏输入处理 | 转镜头需要位移和输入状态。绝对坐标点按无法验证这条链路 |

Windows 的[消息队列](https://learn.microsoft.com/en-us/windows/win32/winmsg/about-messages-and-message-queues)、[鼠标按钮坐标](https://learn.microsoft.com/en-us/windows/win32/learnwin32/mouse-clicks)和[高精度鼠标输入](https://learn.microsoft.com/en-us/windows/win32/dxtecharts/taking-advantage-of-high-dpi-mouse-movement)有不同语义。UE 的[鼠标入口](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Slate/FSlateApplication/OnMouseDown)有带坐标的重载，不能仅因后台点击失败就断言引擎一定丢弃了 `lParam`。

Slate 的[预处理器](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Slate/FSlateApplication/RegisterInputPreProcessor)可以先消费输入。其余指针事件还要确定窗口、构造 `FWidgetPath`、考虑捕获者和控件命中属性。常见按钮要求按下目标，释放时仍在目标内，具体由[点击方式](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/SlateCore/EButtonClickMethod__Type?lang=en-US)决定。Windows 线程的 `hwndCapture` 和 Slate 中捕获某根指针的控件是两个层次。Epic 的[输入路由说明](https://dev.epicgames.com/documentation/en-us/unreal-engine/commonui-input-technical-guide-for-unreal-engine)可作机制参考，不能据此认定该游戏使用 CommonUI。

### 2.2 默认配置和原生边界

**配置。** `DefaultInput.ini` 指定了 `EnhancedPlayerInput` 和 `EnhancedInputComponent`。默认鼠标捕获为 `CapturePermanently_IncludingInitialMouseDown`，锁定为 `LockOnCapture`，启用了视口失焦时清除已按键的选项。鼠标模拟触摸和手势识别均关闭，默认触摸界面为 None。页面代码可以覆盖默认值。包内存在 EnhancedInput、UnLua 2.3.6、XInputDevice、PocoSDK 和 GenericTouchWidget 的运行时模块声明。

**引擎参考。** 若事件交给视口，常见路径为 `SViewport` → [FSceneViewport](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Engine/Slate/FSceneViewport?application_version=5.5) → [UGameViewportClient::InputKey](https://dev.epicgames.com/documentation/en-us/unreal-engine/API/Runtime/Engine/UGameViewportClient/InputKey) 或轴处理 → 本地玩家和 PlayerController → [PlayerInput 输入栈](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Engine/GameFramework/UPlayerInput?application_version=5.5)。增强输入再按映射、修饰器和触发器求值。[GameAndUI 模式](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Engine/GameFramework/FInputModeGameAndUI?application_version=5.5)允许 UI 先处理，未处理的输入才有机会交给玩家控制器。

**边界。** 主程序延迟导入的两个 XInput 项与本机系统库的 [XInputGetState](https://learn.microsoft.com/en-us/windows/win32/api/xinput/nf-xinput-xinputgetstate) 和 [XInputSetState](https://learn.microsoft.com/en-us/windows/desktop/api/xinput/nf-xinput-xinputsetstate) 对应。后者用于手柄输出，例如振动。静态导入不足以确定键鼠走哪条原生分支。本次没有游戏原生 C++ 源码和带符号的运行栈，无法证明它在具体哪一行读取物理光标，也无法锁定输入中心在 UE 帧中的准确执行顺序。

## 3. 界面按键如何到达控制器

**脚本。** 这里从游戏自己的注册和回调开始。名字后的数字为 Lua 行号，范围只对应本次校验过的脚本。

1. `lt_UILoader` 在普通控制器初始化的 1136 行和动态控件创建的 1330 行注册输入绑定列表。列表项可能释放、复用，旧引用会过期。
2. `g_UIManager:2907` 把列表转给 `UIInputManager`。后者在 68–72 行取 `SPUIInputManager`。119–122 行查询动作绑定行并交给原生侧，157–163 行建立注册数据并按控制器 ID 注册。77 和 86 行另有查询实际物理按键状态的路径。由此不能把逻辑键、物理按住和文本输入视作同一能力。
3. **原生交界。** 没有拿到原生管理器选择接收控制器、排序和消费事件的完整实现。能确认 Lua 侧的回调入口为 `VM_SPGameViewModel.OnUIInputHappened`，228 行按控制器 ID 找对象，241 行调用 `OnKeyHappened_UIManager`，258 行另有基础控制器的处理分支。处理结果和上下文影响后续分派。
4. **普通控件事件另有入口。** `VM_SPGameViewModel.OnViewModelEventExecute` 在 125 行检查关闭冷却，129 行转交事件。其 `ExecuteVMEvent` 经 112 行转给 Lua ViewModel。`VM_SPGameViewModel_Lua:464–477` 查找控件对象，检查事件名对应的字段是否为函数，再进行动态调用。另一些按钮在列表初始化时直接绑定委托。

### 3.1 设置齿轮

**配置和脚本。** `SMC_LV1_UserLogin:17–21` 把登录面板关联到 `c_UMG_UserLogin_Main`。第 7 号登录控件配置将 `Btn_Setting` 指向 `UMG_Login_Item`，内层 `Btn_Item` 是 `UMG.Button`。对应的 `BindEvent_Btn_Setting_Btn_Item_OnClicked` 在 530 行调用设置模块的 `OnOpenUI`，再由 `SM_Common_GameSettingUI:58–60` 更新设置选项并打开 `UMG_Setting_Main`。

该面板名对应两套控制器。`SMC_Common_GameSettingUI:7–17` 指向启动阶段的 `c_UMG_Setting_Main_StartUp`，43–53 行指向 `c_UMG_Setting_Main`。本次实测是登录设置。下面的启动阶段分支由配置和观察共同支持，尚无逐帧 Lua 栈证明当时采用的具体对象。

### 3.2 一个标签，三条路径

| 来源 | 进入点 | 后续处理 |
| --- | --- | --- |
| Q/E | `SubLuaControllerConfig:212–216` 给 PC 标签控制器绑定两键 | `c_UMG_Common_Tab_Primary_PC:26–39` 检查触发状态和快捷键开关，以当前索引减一或加一调用 `SelectTabByIndex` |
| 鼠标 | 通用标签项配置中的 `Btn_ClickArea` 是 `SPGameFramework.SPButton` | `c_UMG_Common_Tab_Primary_Base:187` 将条目的 `OnClicked` 绑定到 `OnClickedButtonItem`，226 行解除，255–258 行处理已选项判断和跳转 |
| LB/RB | 启动设置控制器配置绑定两肩键 | `c_UMG_Setting_Main_StartUp:2039–2068` 经 `ChangeTab` 处理方向和边界后调用 `OnTabClicked` |

键盘和鼠标路径在通用标签基类的 `JumpToTabUseIndex` 汇合。124 行由键盘选择进入，258 行由点击进入。135–164 行维护旧、新条目选中状态，必要时选择列表项、滚动并通知。171 行调用注册的 `OnTabSelected`。

设置页在 `InitPlatform:154–157` 选择 PC 子控件，`InitTab:296–303` 取得它的控制器并安装回调。回调在 302 行到达 `OnTabClicked`，320–322 行刷新标题及设置列表。**这解释了 Q/E 能切页而同位置鼠标消息可以失败。** 键盘已经提供了操作语义，鼠标还要先命中当次生成的 `Btn_ClickArea`。

普通设置控制器也有 498 → 509–522 行的选中回调与刷新逻辑，但其 `OnKeyHappened_UIManager:2683–2691` 与启动控制器不同，包含用户中心和社区面板的输入转交分支。不能把启动页的肩键实现套到全部场景。

### 3.3 数值、下拉框和设备切换

- **音量。** 设置列表是 `SPGameFramework.CustomView`，条目里的 `Slider_Settings` 是 `SPSlider`。启动脚本 758–762 行分别绑定数值变化和鼠标捕获结束。1506–1507 行更新进度显示，1538–1539 行在设备类型为 2 的分支调用提交处理，1554–1560 行取得滑条值、与当前值比较，发生变化时调用 `GameSettingSystem.SetSettingValue`。普通设置页的对应提交点为 1992 行。这里的“捕获结束”是控件回调，不能由 Windows 捕获标志直接推定。
- **画质。** `ComboBox_Settings` 是 `SPComboBox`。704 行绑定选择变化，1328 行读取选中索引，1374 行有写入设置的调用。1425–1430 行的菜单项点击回调和选择变化是不同事件。展开、取消、选定新值必须分开验收。
- **输入模式。** `SM_Common_UIManager:118–122` 根据当前主设备类型启用或退出 UI 导航。设置页 188–191 行把设备类型 2 分派到手柄操作。第一次键只切换提示的实机现象与此一致，但不能由此断言第一个键具体被哪个原生函数消费。
- **改键页面。** `OnInputKeyDown:1619` 处理按键类别、冲突检查和重新绑定。没有证据表明它是全局游戏按键入口。

## 4. 角色、镜头和鼠标状态

**配置和脚本。** `s_Common_InputSystem` 的 819–853 行读取输入配置、逻辑键注册表和操作绑定表，建立动作、逻辑键和状态的索引。枚举有 21 种输入状态。135 行动作配置里 24 行标记为原生，111 行未标记为原生。下表是配置中的部分关系，不能代替实机验证或反映用户全部改键。

| 状态 | 逻辑输入 | 表中动作 | 原生标记 |
| --- | --- | --- | --- |
| 大世界、骑乘、飞行骑乘、战斗、聚焦、副本普通状态 | `LK_Move` | `DirectionMove` | 是 |
| 同上 | `LK_Look` | `ViewMove` | 是 |
| 战斗 | `LK_Key_Q`、`LK_Key_E` | `UltimateSkill`、`SelfSkill` | 是 |
| 大世界普通状态 | `LK_Key_Mouse1` | `EnterFocus` | 否 |
| 战斗 | `LK_Key_Mouse1` | `StrafeSkill` | 是 |
| 副本普通状态 | `LK_Key_E` | `SpecialMoveAction` | 是 |

**状态和分派。** 580 行每帧更新输入状态，650 行起根据世界状态和场景细分。1269、1310、1340 行分别有状态组动作、点击、轴值绑定。过滤器为 `UInputHubMessageFilterSystem`。构造阶段 8–9 行注册原生消息和轴值消息回调。1426–1466 行根据绑定句柄、当前输入状态和启用情况分派 Lua 回调，并消费已激活的句柄。不能据此认为所有标为原生的动作都要先进入 Lua。

**可确认的内部模拟。** `SM_Common_InputSystem` 是一层转发。核对了以下调用指令，也找到了调用它们的业务脚本。

| 功能 | 模块入口 → 子系统 → 原生边界 | 脚本中的使用例 |
| --- | --- | --- |
| 移动 | 175 → `s_Common_InputSystem:1532` → `SimulateMoveInput_CPP` | 角色模拟移动控制器 |
| 视角 | 183 → 1542 → `SimulateLookInput_CPP` | 飞行骑乘的演示流程 |
| 逻辑键 | 193 → 1554 → `SimulateLogicKeyInput` | 移动端交互、聚焦、缩放等控件 |

接收者来自游戏实例中的 `USPInputHubSystem`。这些是内部调用点。没有证据表明其中任何一个接受桌面坐标、负责生成完整的 UI 指针序列，或能从外部进程直接调用。

**鼠标数据有多种来源。** 输入中心有平滑位移、未平滑位移、滚轮、当前鼠标状态和屏幕活动点的读取路径。`UIMouseCursorManager` 负责软件指针的资源、样式与缩放，未找到它提供任意坐标点击的证据。`s_Common_InputSystem.SetViewportCaptureMouseMode` 在这版脚本中只有返回指令。`UIUtil` 另有点击容差逻辑，412 行调用平台光标位置查询，554、567、597 行用于按下和位移判断。查到部分商店和咖啡制作页面使用它，没有证据表明设置标签也走这条路径。

## 5. 后台点击的实机对照

**实机。** 窗口客户区为 1280×720。先确认声音页，再向客户区 (442, 42) 的图像标签投递左键。独立窗口覆盖客户区，使用 72 个采样点检查遮挡。异步用 `PostMessage`，同步用有超时的 `SendMessageTimeout`。带移动的组先发三次 `WM_MOUSEMOVE`，按下约 115 毫秒后取帧并释放。按钮前、移动或等待后、按下时、释放后、稳定后各取一帧。

| 组别 | 发送应用激活通知 | 移动消息 | 按下期间线程捕获采样数 | 按下时图标相关系数 | 稳定页面 |
| --- | --- | --- | ---: | ---: | --- |
| 异步 | 否 | 有 | 12 | 0.9983 | 声音 |
| 异步 | 是 | 有 | 11 | 0.9977 | 声音 |
| 异步 | 是 | 无 | 10 | 0.9987 | 声音 |
| 同步 | 是 | 有 | 12 | 0.9979 | 声音 |

四组共 20 帧的左上角标题均匹配声音页。表中的相关系数将图像标签区域与本组按下前的画面做归一化模板比较，不是成功概率。成功对照使用定向按键，E 从图像切到声音，Q 从声音切回图像。回读四条音量显示均未变，画质仍为“极致性能”。

第一轮在下一组准备期间发生前台窗口变化，脚本停止。该未完成组未计入表内。补测后三组时 633 次状态采样中游戏获得前台的次数为 0。脚本没有设置系统光标位置，监控期内系统光标有移动，因此没有把它当作固定变量。测试过程中不依赖手柄，也未调用 Poco。

**能够定位到的范围。** 按下与游戏 GUI 线程的捕获变化在时间上吻合，支持窗口侧对消息有反应。捕获计数表示采样次数，不能证明某个 Slate 控件收到了多少次事件。前一次历史对照中，系统光标与目标对准且游戏位于该点最上层时切页成功，对准但被遮挡时未切页。这一历史对照同时改变了窗口环境，不能用来单独证明某个特定 Win32 API 是根因。

当前缺少这一帧的实际命中路径、指针捕获者、预处理器消费结果和按钮委托日志。本轮测试表明，单独补应用激活通知、改成同步发送或去掉移动消息，都不足以让设置标签生效。尚不能区分原生窗口选择、Slate 位置或悬停状态、控件命中与释放条件等候选原因。项目保留原来的坐标能力声明。

## 6. 中间接入点怎么选

### 6.1 当前客户端可用的入口

| 入口 | 可验证的边界 | 建议 |
| --- | --- | --- |
| [后台键盘](../../plans/silver_city/src/services/background_keyboard.py) | `app.press_key` 经控制服务、目标运行时、游戏会话，投递带扫描码和释放位的窗口消息 | 设置切页优先用 Q/E。先验页面和输入状态，再回读目标标题。不可在战斗中复用菜单假设 |
| [可访问按钮](../../plans/silver_city/src/services/accessible_button.py) | 通过目标窗口的 MSAA 对象单点命中后执行默认动作。已验证齿轮，标签曾返回 1279×720 的底层登录按钮 | 要求活动层、几何、角色和状态一致。默认配置可能只有标题栏。上一轮批量无障碍遍历期间曾崩溃，不建议遍历整树 |
| [Poco](poco-capabilities.md) | 可以给出部分可见结构和候选区域。配置中可见自定义列表、滑条和下拉框，Poco 的声音页样本没有普通 Slider 值 | 用作页面线索。当前实测和[公开 UE 实现](https://github.com/AirtestProject/Poco-SDK/blob/e0ef11802a7cf46663147037172b06c8cf17223c/Unreal/PocoSDK/Source/PocoSDK/Private/PocoManager.cpp)都没有给出可用的控件点击入口 |
| [后台手柄](background-gamepad.md) | 需要显式允许系统级设备。初次输入可能只切换输入模式。实机验证过调音量、打开和取消画质选择 | 保留为可选路径。其他能接收手柄的程序仍可能响应 |

**现有代码如何连起来。** [任务动作](../../plans/aura_base/src/actions/input_actions.py) → [AppProviderService](../../plans/aura_base/src/services/app_provider_service.py) → [ControllerService](../../plans/aura_base/src/services/controller_service.py) → [TargetRuntimeService](../../plans/aura_base/src/services/target_runtime_service.py) → [SilverCitySession](../../plans/silver_city/src/services/bridge_adapter_service.py)。这个会话的 `click` 调用 MSAA，`absolute_pointer` 仍为假。本次测试的普通鼠标消息没有接入 `app.click`。

### 6.2 脚本内部已经存在，但外部还不能直接使用的入口

**按钮事件是最有价值的发现。** `lt_UITestsStep_ButtonClick.Execute` 第 7 行解析目标路径，第 9–10 行检查对象与 `OnClicked.Broadcast`，第 12 行才发出按钮事件。另一个通用工具栏的 `SimulateClickTab` 也有条目定位和委托广播。这个路径可以表达“触发某个已存在的按钮”，不包含鼠标移动、按住、拖动或完整的焦点变化。

`SM_Common_UITests.OnInitialize` 有测试启用条件。包中存在测试代码不表示发行版已启用测试运行器。此次未发现 Aura 可直接调用上述函数的公开进程外协议，也没有尝试开启内部测试功能。现有 [UnLua](https://github.com/Tencent/UnLua) 绑定说明项目代码能够跨 Lua 和 UE 调用，并不自动提供远程执行服务。

### 6.3 能维护游戏工程或得到官方测试桥接时

1. **优先控件语义。** 对可维护的客户端实现有限的“选中标签”“调用按钮”“设置滑条值并提交”等操作。在游戏线程按当前页面和控件标识重新找对象，校验弹层、可见性、启用状态与列表项身份。调用与正常交互共用的业务路径，回传实际页签、值和失败原因。界面失效时停止，不使用上一次快照的控件引用。
2. **确需坐标时使用独立指针。** 在可维护的 UE 工程里，由界面侧管理独立的用户和指针，先限定目标窗口，在正确的 DPI 与坐标空间内命中，再走完整的移动、按下、释放与捕获清理。参考 [LocateWidgetInWindow](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/SlateCore/Application/FSlateApplicationBase/LocateWidgetInWindow?application_version=5.5) 和 [Pixel Streaming 的两种路由](https://dev.epicgames.com/documentation/unreal-engine/API/Plugins/PixelStreamingInput/EPixelStreamingInputType)。后者需要[项目集成](https://dev.epicgames.com/documentation/en-us/unreal-engine/getting-started-with-pixel-streaming-in-unreal-engine)，本客户端未验证有此服务。
3. **移动与视角独立接入。** 以授权游戏侧提供的输入中心或[增强输入动作](https://dev.epicgames.com/documentation/unreal-engine/BlueprintAPI/Input/InjectInputforAction?lang=en-US)为入口，区分当前状态、轴向值、持有及归零。验收要观察角色位移和镜头变化，界面转场、失联或任务停止时释放持续输入。不要用按钮点击是否成功代替这些验收条件。
4. **若要精确查明鼠标在哪层丢失。** 在可观测的开发构建中，对同一次点击记录窗口消息坐标、Slate 指针位置、目标路径、按下和释放的捕获者、控件委托及最终控制器回调。用相同场景的真实点击对照。可使用 [Widget Reflector](https://dev.epicgames.com/documentation/unreal-engine/using-the-slate-widget-reflector-in-unreal-engine) 核对命中树。本次没有这些原生观测数据。

这里的 UE 文档引用包括相邻版本的 API 说明，仅用于解释概念。游戏特有的调用关系以本机字节码、配置和实测为依据。
