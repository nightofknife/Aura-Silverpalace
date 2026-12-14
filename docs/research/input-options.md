# 白银之城后台输入方案对照

2026-12-13 · 国服 PC 1.0.0.17 · UE 5.4.1 · AuraSilverPalace 1.2.0

**现状**　原版游戏留在当前 Windows 桌面，窗口失焦且完全被遮挡，任意客户区 XY 点击和持续拖动都还没有通过实机验收。后台截图、按键和部分控件操作已经可用。没有要求支持最小化。

## 先决定哪些条件可以改变

| 必须保留 | 值得优先评估的方向 | 还缺什么 |
| --- | --- | --- |
| 原 PC 客户端、同一桌面、游戏失焦、任意 XY、不碰用户键鼠 | 查找游戏方已有的独立指针测试接口 | 目前没有已证实可用的入口。不能承诺仅修改外部 DLL 就能完成 |
| 原 PC 客户端、同一桌面、游戏失焦、完成指定任务 | WGC 画面确认，辅以定向按键、可访问控件和可选手柄 | 逐页验证。弹窗、静音和任意拖动仍有缺口 |
| 原 PC 客户端、任意 XY、用户电脑可正常工作 | 先评估独立 Windows 会话或第二台 PC | 游戏在另一个环境中处于前台。同一台电脑中的隔离环境需要验证启动器、图形和权限 |
| 同一个角色、任意触控坐标、用户电脑可正常工作 | 独立安卓真机，模拟器作为备选 | 接受移动端布局并重新标定。需要验证安装、登录、取帧、单点和多触点 |
| 同桌面、真正独立指针、允许测试构建 | 游戏方接入 Slate 虚拟用户，或已有的项目内输入通道 | 游戏方的工程支持或测试客户端。仍须在实际界面检验 |

**看表时的三个区别**　截图坐标可以定位控件。控件动作可以改变数值。只有能指定任意合法位置，连续完成按下、移动、捕获、释放，才算坐标拖动。另一个系统中的前台操作可以隔离用户键鼠，但不能作为当前游戏失焦输入通过的证据。

### 我的选择顺序

1. **保持原要求。** 在有正式测试入口前，保留截图和已有控件路径，停止重复调窗口鼠标消息的延迟。若能取得游戏方支持，先确认是否允许在游戏线程独立命中并分发指针，再决定是否需要额外插件。只有按钮调用权限时，滑杆拖动仍然缺失。
2. **允许另一个桌面使用前台输入，仍要 PC 版。** 有现成副机就先用副机，单机优先评估子会话。先做兼容性检查，只看能否正常启动游戏并持续获取新帧。通过后再考虑输入验收，无须先建完整的虚拟化环境。
3. **允许换客户端。** 有兼容的空闲安卓设备时，优先真机。对同一项任务分别确认移动端控件和触点位置，PC 的 1280×720 坐标不能直接照搬。
4. **每条候选路线只做两项最小验收。** 从登录页单点齿轮，以打开设置为准。再独立准备声音页，拖音乐滑杆一格并确认恢复。两项都通过后再投入完整六步和角色控制。任何环境都应限制在获准的测试范围内。

## 一、当前 PC 客户端已有的路径

| 路线 | 实机证据 | 点击与拖动的边界 |
| --- | --- | --- |
| 01　WGC 窗口截图 | 完全遮挡时能抓到游戏。1.0.0 的两组 90 帧测量，后续单帧中位数约 18 ms，含等帧和页面识别。[测量记录](native-dll.md) | 可以核实状态、数值和轨迹，本身没有输入功能 |
| 02　Poco 界面树 | 登录、图像、声音、展开画质菜单共 12 次只读采样。能找齿轮、部分文字及几何。展开菜单前后统计相同，没读到可用音量值。[采样报告](poco-capabilities.md) | 标准 Click 试验后没有页面变化。公开 [UE 服务端](https://github.com/AirtestProject/Poco-SDK/blob/e0ef11802a7cf46663147037172b06c8cf17223c/Unreal/PocoSDK/Source/PocoSDK/Private/PocoManager.cpp#L98-L138)分发版本和树查询。其他驱动的点击可由[设备输入层](https://poco.readthedocs.io/en/latest/_modules/poco/utils/airtest/input.html)承担 |
| 03　定向窗口按键 | 设置页的 Q/E 切换成功，项目还记录了 Esc。[实机记录](native-dll.md) | 不发送系统键盘事件。只能执行界面已有的按键映射，不能产生 XY 轨迹 |
| 04　MSAA 默认动作与 UIA 控件模式 | 启用 UE 无障碍时，早期适配器成功打开齿轮。部分上层按钮命中了底层登录控件。默认配置下原生 DLL 没有取得按钮。批量遍历期间曾崩溃，原因未定。[控件边界](input-routing.md) | 可通过位置找按钮再执行默认动作。[UIA 的切换与范围值模式](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-implementinguiautocontrolpatterns)取决于游戏提供者。这里未验证静音切换或设值，更没有任意拖动 |
| 05　虚拟 Xbox 手柄 | 已在遮挡下用肩键切页、方向键选中音乐音量、LT/RT 完成 10 → 9 → 10、A/B 展开和收起画质菜单。[手柄记录](background-gamepad.md) | 焦点导航有用，未证实有自由光标。系统级手柄可能被其他软件接收或映射成键鼠。首次切换曾观察到短暂鼠标捕获，不宜当作严格隔离 |
| 06　Windows 鼠标消息 | 对图像标签的 4 组同步、异步和激活对照都未切页。随后中心、齿轮、音乐滑块仍失败。[消息对照](input-routing.md)和[点击、拖动记录](pointer-integration.md) | 能携带 XY，未证明 Slate 接受。齿轮后 119 帧未进设置，滑杆拖动中 29 帧和松开后 194 帧均为 10。不能把窗口线程捕获当成控件消费 |
| 07　严格接收端模式 | 常规查询为 `receiver=0`。指定真实进程与窗口后打开接收端会话返回 `-27`。此前同权限也未查到接收端。[两版清单与只读回执](release-plugin-observations.json) | 失败发生在建立会话时，坐标未送到游戏。它和消息已发、结果未验证的 `-17` 是两个阶段 |

历史上系统鼠标正好在目标位置且游戏处于该点最上层时有一次切页成功。遮挡时没有复现。它同时改变了可见区域和输入环境，不能证明具体哪一个 Win32 或 Slate 函数导致失败。提高权限只涉及有无权限投递消息，不能凭空产生游戏接收端。

## 二、把游戏放在独立输入环境

这是保留用户当前鼠标键盘，又要求任意 XY 时最值得比较的一组路线。每项均未在本项目完成实机验收。若必须操作正在运行的同一 PC 窗口，这组全部不符合要求。

| 路线 | 用户桌面如何隔离 | 成本和最先核实的条件 |
| --- | --- | --- |
| 08　Windows 子会话 | 游戏和测试程序在另一个交互会话内运行，游戏在该会话前台。主桌面继续工作 | 无须另购电脑，但需要独立会话环境和相应许可。先核对启动器登录、管理员权限、DX12 渲染和持续新帧。最小化或断开连接另测 |
| 09　带 GPU 的 Windows 虚拟机或云桌面 | 客体系统有自己的桌面和输入。客体内的测试程序负责取帧、输入和回读 | 图形配置与维护成本较高。先验证平台允许、客户端能启动、显卡功能和帧率。普通虚拟显示适配器不足以保证 3D 游戏可运行 |
| 10　第二台 Windows 游戏电脑 | 在另一台电脑本地处理坐标和画面，当前电脑只查看结果。两台电脑无需共享输入设备 | 已有副机时优先。保留 PC 版布局，仍要校准分辨率和 DPI。若用普通远程控制软件把主机键鼠转过去，仍会影响用户操作 |
| 11　独立安卓真机 | 游戏占用手机前台，触点和截图都在手机侧。PC 键鼠可独立使用 | 已有兼容手机时优先。先核对角色、截图可读性、按钮和滑杆。移动摇杆与镜头并发需要多触点，不能由一次滑动推断 |
| 12　安卓模拟器 | 安卓实例内的触控坐标与宿主桌面分开。只有走设备侧触控才有此优势 | 核实游戏对模拟器的支持范围、图形兼容、切后台后是否停帧、屏幕旋转和分辨率。没有本游戏兼容证据，不能由安装了模拟器推断 |

本机只读检查得到 Windows 专业版，系统报告虚拟化已运行，可见 Hyper-V PowerShell 模块、RTX 3060 Laptop GPU 和 MuMu 虚拟显示适配器。[Windows 子会话状态查询](https://learn.microsoft.com/en-us/windows/win32/api/wtsapi32/nf-wtsapi32-wtsischildsessionsenabled)成功，结果为未启用。本轮没有开启子会话、安装程序、开虚拟机或调整系统设置。

微软说明了[子会话的生命周期](https://learn.microsoft.com/en-us/windows/win32/termserv/child-sessions)。[Power Automate 画中画](https://learn.microsoft.com/en-us/power-automate/desktop-flows/run-desktop-flows-pip)区分完整子会话和同一会话内的虚拟桌面模式，后者不支持直接鼠标键盘和图像自动化。另有[远程窗口最小化和权限限制](https://learn.microsoft.com/en-us/troubleshoot/power-platform/power-automate/desktop-flows/ui-automation/uipi-issues)。[GPU 加速说明](https://learn.microsoft.com/azure/virtual-desktop/enable-gpu-acceleration)仅能证明平台具备相应能力。

[国服预下载公告与 FAQ](https://www.taptap.cn/moment/880178663713145952)确认同一服务器、同一角色在 PC、安卓、iOS 进度互通。互通不代表支持同时在线，也不证明移动端布局和 PC 一样。[Android UiDevice](https://developer.android.com/reference/androidx/test/uiautomator/UiDevice)提供设备屏幕的点击、拖动与截图能力。[模拟器图形加速](https://developer.android.com/studio/run/emulator-acceleration)仍依赖运行环境。尚未测试本游戏安卓端。

## 三、游戏方能提供测试宿主或维护工程

以下路线以项目方允许在客户端内执行相应功能为前提。某个模块存在、某个服务已启动、某种操作已开放、操作确实改变了界面，需要分别核实。

| 路线 | 真正能解决的问题 | 本机证据和限制 |
| --- | --- | --- |
| 13　游戏方现有的自动化接口或控件动作 | 直接请求打开设置、按确认、切换静音或提交数值。可以在控件层回读结果 | 静态材料里存在测试按钮动作。没有外部可用的正式调用接口。按控件执行不包含完整拖动轨迹 |
| 14　Slate 独立虚拟指针 | 同桌面失焦时按游戏客户区像素命中，独立管理悬停、按下、捕获、移动、释放和取消。最匹配严格 PC 需求 | 已有[项目侧模块源码](../../native/silver_city/ue/INTEGRATION.md)及 Windows DLL。可由游戏工程直接集成，或由已有正式宿主注册，未在目标引擎编译或运行。自定义控件仍可能读取硬件光标 |
| 15　UE Pixel Streaming | 游戏方可以将画面和指针输入组成独立通道。Epic 的[输入路由](https://dev.epicgames.com/documentation/unreal-engine/API/Plugins/PixelStreamingInput/EPixelStreamingInputType)区分窗口与控件 | 需要[项目集成](https://dev.epicgames.com/documentation/en-us/unreal-engine/getting-started-with-pixel-streaming-in-unreal-engine)。两份清单没有匹配该插件。普通投屏或远程看画面不能替代它 |
| 16　UE Automation Driver | 面向项目自动化测试，能执行移动、点击和拖放 | [Epic 说明](https://dev.epicgames.com/documentation/unreal-engine/automation-driver-in-unreal-engine)指出启用时会拦截应用收到的大部分平台输入。适合专用测试构建，未在当前客户端验证可用 |
| 17　游戏方预设的 Remote Control 或脚本测试动作 | 适合项目方已经开放的固定动作和可验证状态，能力取决于明确暴露的接口 | 项目描述启用了 RemoteControl，清单还出现 UnLua。[UE 5.4 打包项目默认关闭 Remote Control](https://dev.epicgames.com/documentation/en-us/unreal-engine/remote-control-for-unreal-engine?application_version=5.4)。[UnLua](https://github.com/Tencent/UnLua)是工程内脚本支持，二者都没有证实对当前原版开放 XY 操作 |
| 18　Enhanced Input 或项目角色动作 | 移动、转向、镜头、技能等动作有自己的输入状态。可在正式测试构建里分别验证按下、持续和归零 | 配置可见相关动作。没有实测角色位移和镜头转动。[引擎输入动作](https://dev.epicgames.com/documentation/unreal-engine/BlueprintAPI/Input/InjectInputforAction)不会自动变成 UMG 点击 |
| 19　VR / OpenXR 或 Widget Interaction | 工程可给交互组件分配独立用户和指针，适合已接入的空间 UI | [Widget Interaction](https://dev.epicgames.com/documentation/unreal-engine/umg-widget-interaction-components-in-unreal-engine?lang=en-US)依赖场景组件和命中关系。当前登录平面 UI 没有已证实的外部 VR 入口 |

[发行包记录](release-plugin-observations.json)涵盖 9 个项目包。基础包和 1 号补丁的插件清单分别有 336 和 338 条记录。两份均未列出 AuraPointer。十份单独的插件描述未能按严格 JSON 解析，不能用这次检查排除所有未公开或已静态编入的能力。相邻 UE 版本的文档只解释引擎机制，不代表国服 5.4.1 已具备相同行为。

## 四、容易混淆的替代思路

| 路线 | 为什么单独使用仍不满足原始要求 |
| --- | --- |
| 20　窗口嵌入、重设父窗口、缩略图或视频转发 | 改变呈现或容器。要操作内部 UI，仍需能把输入交给目标游戏的接收通道。上游有游戏内协作端时，移植外框无法复制这部分能力 |
| 21　第二显示器、虚拟显示器、Windows 多桌面 | 可以调整可见范围和窗口布局。仍未得到第二组独立指针与焦点。微软区分[活动输入桌面](https://learn.microsoft.com/en-us/windows/win32/winstation/desktops)和[窗口的虚拟桌面归属](https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nn-shobjidl_core-ivirtualdesktopmanager) |
| 22　系统鼠标或快速移走再复位 | [SendInput](https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-sendinput)操作共享输入流。即便最终坐标没变，也可能抢占操作或误点，直接违反主桌面键鼠隔离要求 |
| 23　Windows 触摸、笔、精确触控板 | [触摸输入](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-injecttouchinput)面向会话桌面，可能触发[窗口激活](https://learn.microsoft.com/en-us/windows/win32/inputmsg/wm-pointeractivate)。[触控板手势](https://learn.microsoft.com/en-us/windows/win32/input-precisiontouchpad/precision-touchpad-portal)也不能保证把任意接触点投给被完全遮住的 HWND。没有在共享桌面做触摸试验 |
| 24　第二只鼠标、虚拟 HID 或多指针软件 | [Raw Input](https://learn.microsoft.com/en-us/windows/win32/inputdev/about-raw-input)允许应用区分设备来源。是否为第二只设备建立独立命中、焦点和捕获，仍由应用决定。普通游戏没有因此自动获得第二个 Slate 指针 |
| 25　调试附加、事件追踪或 Widget Reflector | 用于定位事件在哪一层丢失，不天然提供输入功能。工程方可在开发构建中用 [Widget Reflector](https://dev.epicgames.com/documentation/unreal-engine/using-the-slate-widget-reflector-in-unreal-engine)核对目标路径，结合控件和页面回执诊断 |

## 五、侵入性方案与风险

这些类别只用于判断系统边界和风险，未对当前客户端实施。不能把它们计入已可用方案。

- **强制载入代码、挂钩或改写运行中的进程。** 涉及改变第三方客户端的执行行为，容易引入版本耦合、崩溃、线程或状态一致性问题。即便能在进程内执行，也仍需证明命中、捕获和实际界面结果。
- **修改客户端文件、运行状态或利用未开放的调试功能。** 涉及完整性与权限边界。即便局部设置值改变，也不能证明正常交互和提交路径成立。
- **底层驱动拦截、硬件伪装或规避保护。** 影响范围可能扩大到整个系统，无法由设备层的成功证明游戏处理了指定控件，和键鼠隔离要求存在冲突。
- **私有网络协议或直接改服务端请求。** 服务端业务动作不能证明本地 UI 的点击、滑动和镜头控制。涉及账号、数据一致性和服务授权风险。

[国际服 2026-12-11 公告](https://silverpalace.elementagames.com/en-us/newsDetail?id=161)明确限制第三方自动化与模拟输入。国服、具体账号和专项测试授权的适用范围需单独判断。独立设备、远程桌面和虚拟化只改变运行环境，不自动改变许可范围。

## 六、用最初的六步验收

| 步骤 | 现有证据 | 通过条件 |
| --- | --- | --- |
| 中心进入游戏 | 1280×720 的 (640,360) 后台消息未触发页面变化 | 实际进入加载或出现预期弹窗，记录当时服务状态 |
| 点击弹窗确认 | 曾命中下层整屏登录按钮 | 确认上层弹窗消失且后续页面正确，不能对底层控件执行默认动作 |
| 打开设置 | 无障碍开启时成功过，普通消息失败 | 如果考核 XY，只记录坐标输入能否独立打开设置 |
| 切换声音页 | Q/E 和手柄均成功过，仍缺坐标输入成功证据 | 标题和音量控件同时出现 |
| 点击主音量图标静音 | 已验证的是手柄调节音乐音量。主音量静音图标仍未验收 | 观察主音量图标和对应状态改变，单独记录原值和恢复结果 |
| 右上角 X 关闭 | 有返回键路径。点击指定位置的关闭按钮仍未通过 | 核对已退出设置且回到预期起始页面 |
| 追加拖动验证 | (1207,251) → (1186,251) 的消息拖动未改变音乐音量 | 观察移动过程及松开后数值，确认 10 → 9 后才反向恢复并回读 10 |

**通用验收**　固定游戏版本、页面、分辨率和 DPI。分开记录输入已发送、目标控件已处理、画面结果已确认。监测真实前台窗口、游戏捕获、光标裁剪以及是否影响用户正常操作。用户可自己移动鼠标，不能把“光标没动”当作唯一证据。结果不明确时停止，避免重复提交。

**工程取舍**　保留当前 C++ 截图和回读能力。上层分别表达坐标手势、控件动作、焦点导航、角色动作。没有被明确允许的能力不得互相冒充。对严格 XY 测试禁止自动切成按键、手柄或系统鼠标。对独立会话测试单列结果，避免误报成原窗口后台操作。
