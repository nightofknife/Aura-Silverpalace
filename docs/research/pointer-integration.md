# 白银之城后台坐标输入的实机结果与接入条件

2026-12-13 · 国服 WindowsClient Shipping 1.0.0.17 · UE 5.4.1 · AuraSilverPalace 1.2.0

**当前发行版没有接通内部指针。** 在游戏同权限、失焦、被遮挡、客户区 1280×720 的情况下，登录设置齿轮没有打开页面，音乐音量滑块也没有移动。本报告只把真实游戏画面当作业务结果。

## 实机复查

测试绑定真实游戏进程 32648 和窗口 655538。两次均为同一窗口。SDK 和实测程序所用 DLL 的 SHA-256 一致，为 `E67897A27AFC3FE22490A2BDF155013CC97D00E38A97F90A9DC3BC605FD9EDE5`。没有激活或挪动游戏、设置系统光标、发送键盘或手柄输入。测试时未修改游戏文件和启动参数。两轮操作前后的 72 个采样点均未直接露出游戏窗口。

| 位置或步骤 | 实际调用 | 真实结果 |
| --- | --- | --- |
| 查询登录中央、齿轮和音乐滑块 | 只读 `asp_hit_test` | 均返回 -27。登录中央为普通权限读数，后两点在同权限复核。没有接收端，查询未产生输入。 |
| 限定游戏接收端 | 齿轮位置检查 `asp_click` 和拖动保护 | 两项均为 -27，标记 0，没有送入指针事件。 |
| 点击登录页设置齿轮 | 只发一次 `asp_click(1238,220)`，窗口消息模式 | -17，121 ms。后续 119 帧中 118 帧是登录页，1 帧未分类，没有图像页或声音页。 |
| 进入声音页 | 用户手动进入后切回后台 | 初始音乐音量 10，其余三行也为 10。 |
| 拖音乐滑块一格 | 只发一次 `asp_drag(1207,251,1186,251,460)`，窗口消息模式 | -17，总耗时 538 ms。拖动期间 29 帧、松开后 194 帧均显示 10，未观察到滑块位移，未执行重复拖动或回拖。 |

`-27` 为 `ASP_NO_POINTER_HOST`，在调用游戏处理函数之前返回。`-17` 为 `ASP_UNVERIFIED`，两次窗口操作标记均为 131，即已发送、已释放、使用窗口消息。两者都没有 `ASP_POINTER_HANDLED` 或 `ASP_VERIFIED` 标记。

**拖动时有没有短暂生效？** 在实际游戏窗口另开只读取帧的 WGC 管线，避开 1.1.0 的会话锁冲突。时间段按进入和退出 DLL 调用分开。29 帧中有 27 帧读到游戏 GUI 线程拥有鼠标捕获。音乐滑杆中心行的亮像素计数从始至终都是 207，右端滑块仍在原位。DLL 自己在释放后又采到 45 帧，45 帧都符合初始值。两条采样管线时间重叠，不能相加算作不同帧。前后截图中四行图标、数字和滑轨区域的 RGB 最大单通道差均为 1。该检查能排除持续可见的数值变化，不能排除两帧之间的瞬时行为。

点击期间 594 次状态采样、拖动期间 331 次采样均未发现游戏获得前台或光标裁剪范围变化。点击期间观察到系统鼠标位置变化，拖动期间位置未变。Windows 线程捕获和 Slate 某个控件的指针捕获属于不同层次。前者不能证明按钮收到 `OnClicked`，也不能证明滑杆收到 `OnMouseCaptureBegin`。

本机证据在 `dist/silver_city/real-client-1.2.0/`，包含点击与拖动前后画面以及两份日志。没有保存账号、游戏运行内存或完整控件树。

## 从指定像素到游戏回调

[静态核对结果](pointer-routing-observations.json)保留 20 个脚本和控件配置的指纹、14 条控件记录和 21 条函数记录。与[上一轮数据](input-observations.json)交叉核对了 13 份相同来源的指纹。其他 7 份补充了登录设置、音量和弹窗信息。行号来自 Lua 5.4 字节码中的调试信息。此处仅检查了符号和调用位置，没有执行游戏脚本。归档静态内容不能证明运行时加载顺序或某条分支实际执行过。

| 环节 | 在本机数据中确认的路径 | 能得出的结论 |
| --- | --- | --- |
| 登录开始 | `UMG_UserLogin_Main.Button_Start` 为 `UMG.Button`，配置包含按下、点击和释放。控制器 `BindEvent_Button_Start_OnClicked` 第 467–501 行包含 472 行进入条件判断、477 行排队检查和 483 行流程状态检查。 | 同一画面可能对应没有收到点击，也可能对应回调提前返回。未取得运行时调用栈，无法只凭画面确定分支。 |
| 提示框确认 | 启动决策框 83–91 行、确认文本框 43–48 行、通用对话框 92–99 行都存在回调和关窗路径。 | 三个候选。缺少该提示框的运行时身份，不能仅凭“确认”二字绑定具体事件。 |
| 齿轮 | 登录控件 `Btn_Setting` 引用 `UMG_Login_Item`，其中的 `Btn_Item` 为普通 UMG 按钮。启动资源与基础 UI 资源的指纹不同，二者都指向该按钮类型。登录控制器 529–531 行的点击处理调用 `OnOpenUI`。 | 能核实目标事件，但目前没有收到该事件已执行的回执。 |
| 声音标签 | 启动主界面使用 `UMG_Common_Tab_Primary_PC_StartUp`。通用标签处理以选中项切换，设置控制器 302、320–322 行更新标题和列表。 | 过去 Q/E 成功只证明标签逻辑有效。不能当作坐标命中证据。 |
| 静音图标 | 启动列表槽中的 `Check_Disclaimer` 为 `UMG.CheckBox`。第 755–756 行注册 `OnCheckStateChanged`，转到 `OnAudioStateChanged`。第 1468 行读取勾选状态，1469 行保存原值，1470、1471 行在置零分支分别写入滑杆和设置值，另一分支在 1485–1487 行恢复数值并刷新。 | 喇叭应作为复选框验证。仅广播普通按钮事件不能覆盖这条路径。 |
| 音量拖动 | `Slider_Settings` 为 `SPGameFramework.SPSlider`。第 758–759 行绑定值变化，761–762 行绑定鼠标捕获结束。第 1506–1507 行更新进度，1527–1534 行同步勾选。第 1554–1560 行读取控件、比较并视情况提交。 | 需分别检查移动时的显示值和释放后的稳定值。取消捕获也可能导致业务回调，不能把释放当成回滚保证。 |
| 右上角关闭 | 启动设置主界面引用 `UMG_Common_Top_StartUp_V2`。关闭组回调第 956–971 行包含登录阶段关闭面板和其他状态的不同退出分支。 | 关闭结果按原来的页面核验。 |

设置列表初始化还包含可编辑条件。在第 752–755 行附近有滑杆显示和复选框启用的路径，765、767 行附近有滑杆不参与自身命中、复选框禁用的路径。哪一帧采取哪条分支仍需实机回执。

**光标来源。** 在本次抽样的 11 个脚本里，`UIUtil` 第 412 行直接查询平台鼠标位置。其点击容差逻辑第 554、567、597 行调用获取光标位置的辅助函数。未在所选登录、设置和通用标签脚本中找到同一组直接读取符号。不能排除间接调用、Slate 内部查询、项目原生组件或设备过滤。不应将失败定位到一个尚未验证的 Win32 API。

## DLL 在什么条件下能直达控件

[Windows 消息](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-mousemove)只把坐标交给窗口。UE 后续还要选择窗口、用户、指针及控件路径。按钮的[点击方式](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/SlateCore/EButtonClickMethod__Type)决定何时产生点击，滑杆另有[捕获和数值事件](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Slate/Widgets/Input/SSlider?application_version=5.3)。项目自定义控件可以改变通用处理方式。

[注册实现](../../native/silver_city/src/pointer_host.cpp)要求目标窗口所属线程注册接收端。[UE 模块](../../native/silver_city/ue/AuraPointer/Source/AuraPointer/Private/AuraPointer.cpp)提供这一调用。启动后，模块使用虚拟用户和指针，按画面物理像素中心映射到游戏客户矩形，查询该窗口的[命中网格](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/SlateCore/Input/FHittestGrid?application_version=5.5)，再调用 [Slate](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Slate/Framework/Application/FSlateApplication?application_version=5.5) 分发移动、按下、经过的中间点及抬起。捕获和释放限定为[虚拟用户自己的指针](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Slate/Framework/Application/FSlateUser?application_version=5.5)。只读查询不会写入指针位置。

检查本机安装目录后，`SDKGamedata` 下只有一个版本数据文件，`UnrealEngine/5.4` 下只有保存的配置。游戏和引擎的外置插件目录里看到的是 Wwise、DLSS、Streamline、FSR 和 XeSS 的运行库。没有找到可编译的游戏工程、可用于此模块的外置构建清单、游戏方提供的坐标接收 SDK 或可用的本地 UE 构建工具。包内项目描述与插件清单另行核对，见下文。

- [UE 插件](https://dev.epicgames.com/documentation/en-us/unreal-engine/plugins-in-unreal-engine)须由能够加载它的工程或宿主启用。[插件管理器](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Projects/Interfaces/IPluginManager?application_version=5.5)属于应用内部。给外部程序替换 DLL、把插件源码放入安装目录或单独添加启动参数，均不能证明模块已加载。
- [Automation Driver](https://dev.epicgames.com/documentation/unreal-engine/automation-driver-in-unreal-engine?lang=en-US)本身是内部测试模块。激活时会阻断该应用接收到的大部分平台输入，不适合直接假定它能与用户操作并存。[Pixel Streaming](https://dev.epicgames.com/documentation/en-us/unreal-engine/getting-started-with-pixel-streaming-in-unreal-engine)也依赖项目已接入对应模块。本机未验证这两者存在可用入口。
- 已核对的 `lt_UITestsStep_ButtonClick` 只包含控件路径解析、委托广播等语义操作。此前[已验证的 Poco](poco-capabilities.md)适合只读辅助定位，未证实支持点击和拖动。本轮没有重新查询 Poco 或无障碍树。

**结论。** 能控制工程构建或取得游戏方正式加载入口时，接收端才有机会在游戏线程里工作。现有发行版没有满足这项条件。1.2.0 的 Windows DLL 已编译，附带的 UE 源码未在 UE 5.4.1 中编译或加载。未实测游戏内部的虚拟指针。实际应用必须以命中、控件消费及最后画面或数值三个层次分别验收。

## 发行包是否已经提供加载入口

[清单与只读回执](release-plugin-observations.json)记录本次范围、原始元数据指纹和工具读数。只检查 `Project-WindowsClient` 的基础包和 0 到 7 号补丁包。9 份主索引与 9 份完整目录索引通过各自的 SHA-1 核对，含覆盖项有 19,696 条记录。索引一致性不能证明文件签名或运行时加载状态。

| 对象 | 核对结果 |
| --- | --- |
| 包内 `SilverPalace.uproject` | 1 个项目模块、16 个插件引用，额外插件目录数为 0。含启用的 `RemoteControl` 引用。仅有描述文件无法编译游戏。 |
| 两版 `SilverPalace.upluginmanifest` | 基础包 336 条、1 号补丁 338 条。对插件文件名和模块名做精确匹配，均未列出 `AuraPointer`、`AuraSilverPalace`、`AutomationDriver`、`RemoteSession` 或 `PixelStreaming`。两版都列出 `EnhancedInput`、`GenericTouchWidget`、`RemoteControl`、`PocoSDK` 和 `UnLua`。 |
| 单独的 `.uplugin` 描述 | 共 325 条，其中 10 条未按严格 JSON 解析。上述名称核对依据为两份均已解析的清单。没有据此推断所有模块的实际装载情况。 |

[Epic 的 UE 5.4 Remote Control 文档](https://dev.epicgames.com/documentation/en-us/unreal-engine/remote-control-for-unreal-engine?application_version=5.4)说明，打包工程默认关闭该功能。它用于访问工程暴露的属性和函数。项目引用它无法证明本客户端已有可用服务、控件坐标接口或原生插件加载接口。[UnLua](https://github.com/Tencent/UnLua)提供工程内的脚本支持。现有 Poco 读数也未证明有独立输入能力。本次没有连接调试服务、执行游戏脚本或对客户端进行改写。

Aura 工程接入包中的 `AuraSilverPalace.dll` 提供 C 接口，`AuraPointer` 提供 UE 游戏线程回调。两者缺一不可。模块在 `PostEngineInit` 启动后才读取启用开关。它找到游戏视口，在窗口所属线程注册指针事件与命中查询。UE 可以采用[不同的模块链接方式](https://dev.epicgames.com/documentation/unreal-engine/unreal-build-tool-in-unreal-engine)，不能单凭外置 DLL 数量判断本机客户端的具体链接方式。

## 直接绑定真实客户端复核

新版 [aspctl](../../native/silver_city/tools/aspctl.cpp) 增加 `--pid` 与 `--receiver-hwnd` 组合，调用现有 `asp_open_pointer`。该模式只接受已注册的接收端，避免把游戏方的非 Shipping 测试目标排除在外。常规 `asp_open` 保留原有发行版路径检查。详见[工程接入和验收说明](../../native/silver_city/ue/INTEGRATION.md)。

本轮在进程 32648、窗口 655538 上使用普通权限，游戏为管理员权限。两次 WGC 截图均为声音页，客户区 1280×720，时间戳不同。常规查询前后均为 `receiver=0`。明确指定窗口后，查询接收端、音乐滑杆起点 (1207,251) 和终点 (1186,251) 都在打开会话时返回 `-27`。游戏未收到命中查询。两次状态检查均为后台且未最小化。此前同权限的结果见本文首节。

本次只读复核未发点击或拖动，没有使用其他窗口、系统键鼠、手柄或前台切换。没有修改游戏安装和用户配置，也未重启游戏。当前尚缺游戏方集成了该模块的测试客户端，或能在视口所属线程正式注册回调的受支持接口。
