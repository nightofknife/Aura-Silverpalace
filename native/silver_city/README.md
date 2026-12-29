# AuraSilverPalace 原生 SDK

Windows x64 · C++20 · SDK 1.2.0 · C ABI 1 · 白银之城国服 1.0.0.17

`AuraSilverPalace.dll` 由调用方加载。它通过进程路径、窗口类和 PID 绑定发行版游戏窗口，使用 Windows Graphics Capture 读取客户区。没有 Python 运行时依赖，无须把文件放进游戏目录。现有发行版没有已验证的 UnLua 或 `USPInputHubSystem` 对外调用入口。本库提供窗口外控制。

## 快速使用

在解压目录下用 PowerShell 运行。游戏需为窗口模式，允许被其他窗口完全遮挡。**游戏可以在前台或后台运行，切换窗口不会中断操作。** 最小化时仍可向已绑定的窗口投递单次按键。需要画面或客户区坐标的操作须先还原窗口。游戏以管理员权限运行时，输入调用方需要相同权限。截图可以先用普通权限试。

```powershell
.\bin\aspctl.exe info
.\bin\aspctl.exe pointer
.\bin\aspctl.exe capture
.\bin\aspctl.exe view-benchmark 60
```

`info` 显示 PID、窗口、客户区、前台、最小化和权限状态。`capture` 默认只返回帧信息。要主动保存一张图，可运行 `aspctl.exe capture .\frame.bmp`，只允许新文件。自动选择存在歧义时在命令前加 `--pid 进程号`。

在 1280×720 中文版的图像设置页上验证切换。每一步先确认来源页，再确认连续两帧都到达目标页。同一页重复调用不投递按键。

```powershell
.\bin\aspctl.exe tab audio
.\bin\aspctl.exe tab graphics
```

## XY 点击和拖动

坐标使用游戏客户区的物理像素，与 `asp_capture` 返回的图像一致。左上角为 `(0, 0)`，不加标题栏、屏幕偏移或系统缩放。1280×720 的右下角为 `(1279, 719)`。下列示例独立执行，不构成自动操作序列。

```powershell
.\bin\aspctl.exe pointer
.\bin\aspctl.exe hit 640 360
.\bin\aspctl.exe --require-receiver click 640 360
.\bin\aspctl.exe --require-receiver drag 1040 145 1180 145 450
```

**先看 `pointer` 显示的通道。** 两种方式都不调用系统鼠标、不切前台，不需要开启 UE 无障碍。这里的坐标操作不会按页面改成快捷键，也不要求控件有名称。

| 通道 | 实际行为 | 如何判定 |
| --- | --- | --- |
| `receiver` | 已接入的应用在自己的 UI 线程处理独立指针 | 同一次操作的按下、移动和抬起被接收后返回 `ASP_OK` 和 `ASP_POINTER_HANDLED`。界面实际结果仍需回读。 |
| `window-unverified` | 直接向已绑定 HWND 发送带客户区坐标的 Windows 鼠标消息 | 发送完成返回 `ASP_UNVERIFIED`（-17），命令行退出码为 1。没有控件回执时不要自动重试。 |

本机发行版未发现接收端。1.1.0 实测中，游戏失焦时点击中心没有进入加载，窗口消息可能被忽略或使用真实光标位置。**不要在有误操作风险的位置使用窗口消息。** 只接受有回执的方式时，加 `--require-receiver`。显式指定 `--window-messages` 可单独测试窗口消息。

### 只读检查坐标

`hit X Y` 仅查询游戏侧接收端，不发送鼠标、键盘或手柄事件，也不经过 MSAA。查询结果只描述当次的 Slate 路径。未集成接收端、未注册查询、命中空白和控件未响应是不同的结果。

| 结果 | 含义 |
| --- | --- |
| `ASP_NO_POINTER_HOST`（-27） | 当前窗口未找到合作接收端，未投递坐标查询。本机发行版的实测结果。 |
| `ASP_NO_HIT_TEST`（-30） | 有接收端，但未注册查询回调，例如旧版接收端。 |
| `ASP_OK` 且 `blocked=1` | 当前窗口、虚拟用户或模态状态不允许分发。 |
| `ASP_OK` 且 `hit_path=0`、`blocked=0` | 本次没有找到有效的命中路径。 |
| `ASP_OK` 且 `hit_path=1` | 查看 `button`、`checkbox`、`slider`、`viewport`。这些是路径中的已知 Slate 控件类别，用户自定义控件可能无法分类。 |

`captured` 和 `dragging` 分别表示该虚拟指针的捕获状态和该虚拟用户的拖放状态。命中检查不会把鼠标移到目标处。查询后页面仍可能变化，每次真正执行操作均重新计算命中。

```cpp
// s is an open session. Example for a button expected at this location.
uint32_t flags = 0;
AspReceipt clicked{};
auto rc = asp_pointer_mode(s, ASP_POINTER_RECEIVER);
if (rc == ASP_OK) rc = asp_hit_test(s, 640, 360, &flags);
if (rc == ASP_OK && (flags & ASP_HIT_BUTTON) &&
    !(flags & (ASP_HIT_BLOCKED | ASP_HIT_CAPTURED | ASP_HIT_DRAGGING))) {
    rc = asp_click(s, 640, 360, &clicked);
}
// A hit alone is never a completed click. Inspect clicked.flags and the next frame.
```

`asp_pointer_info` 返回当前模式、是否已注册接收端和客户区尺寸。打开会话时选择通道，之后可用 `asp_pointer_mode(s, ASP_POINTER_RECEIVER)` 或 `ASP_POINTER_WINDOW` 显式选择。接收失败不会自动降级或补点。

- `asp_click` 先移动到目标，再按住左键约 65 毫秒，原位松开。
- `asp_drag` 在起点按下，按时间插值经过中间点，抵达终点再松开。移动时间为 16 至 10000 毫秒，实际总耗时还包括悬停、松开和调度。拒绝相同的起终点及任何越界点。
- 取消、最小化或窗口位置和尺寸变化时停止。发送方意外退出时由接收端超时清理。取消只保证尝试释放本次所持状态。部分控件会在捕获结束时提交当前值，不能承诺回滚，需另行核实画面。
- `bin/asp_pointer_test.exe` 创建独立的屏幕外测试窗口并执行点击和拖动，不打开或控制游戏。可用于检查指针路径、双向拖动、超时和中断释放。

### 游戏侧接收

包内 `ue/AuraPointer` 提供授权 UE 工程的插件源码和对应的 x64 依赖。将整个目录加入该工程的 `Plugins`，启用插件后编译 Win64 独立客户端，在受控测试环境下以 `-AuraPointer` 启动该构建。原版启动器或发行版仅添加参数不会加载插件。插件尚未在 UE 5.4.1 工程内编译或实测。

对游戏方提供的开发构建，使用本次更新的 `aspctl` 和[接入与验收说明](ue/INTEGRATION.md)。`--pid` 配合 `--receiver-hwnd` 按模块就绪日志精确绑定一个已注册的视口，不要求可执行文件带 Shipping 后缀。只允许 `info`、`pointer`、`hit`、`click`、`drag`，禁止窗口消息、键盘、手柄和自动重选窗口。原有发行版识别条件保持不变。旧版 1.2.0 压缩包中的命令行没有此参数。

应用侧通过 [aura_pointer_host.h](include/aura_pointer_host.h) 注册自己的主窗口和 `asp_pointer_host_set_hit_handler` 回调。每次只在该窗口的 UI 线程回调。UE 示例使用虚拟用户槽位 7、指针 1，项目需预留该虚拟用户。它按客户区坐标查询本窗口的命中网格，并将事件交给 Slate。在自己的测试构建中同时指定 `-AuraPointer` 和 `-AuraPointerTrace` 可记录路径深度、类型标记、处理回执和捕获状态。日志不记录控件文本。自定义控件如果另行读取硬件光标，仍需在项目侧适配。关闭应用前在窗口所属线程调用 `asp_pointer_host_close`。

接收端只在应用主动注册时工作。它使用本地 Windows 窗口消息，同一桌面上有权限的其他进程也可能向它发送坐标事件。仅在自己的测试构建中启用。接口不接收脚本、内存地址或通用命令。调用方可对已注册窗口使用 `asp_open_pointer`，这种会话只允许指针操作、状态、取消和关闭。

## 原生调用

把 `include` 加入包含目录，链接 `lib/AuraSilverPalace.lib`，将 `bin/AuraSilverPalace.dll` 放到宿主程序旁。DLL 和示例均使用静态 MSVC 运行库。调用方自行管理句柄和缓冲区，一个进程可以持续复用同一会话。

```cpp
#include "aura_silver.h"
#include <cstdio>

int main() {
    AspSession* s = nullptr;
    auto rc = asp_open(ASP_ABI, 0, &s);
    if (rc != ASP_OK) {
        std::puts(asp_error(rc));
        return 1;
    }
    AspFrame f{};
    const uint8_t* bgra = nullptr;
    rc = asp_capture_view(s, 2500, &f, &bgra);
    if (rc == ASP_OK && f.page == ASP_PAGE_GRAPHICS) {
        AspReceipt r{};
        rc = asp_select_tab(s, ASP_PAGE_AUDIO, &r);
        if (rc == ASP_OK && (r.flags & ASP_VERIFIED)) {
            std::puts("audio page confirmed");
        }
    }
    if (rc != ASP_OK) std::puts(asp_error(rc));
    auto closed = asp_close(s);
    return rc == ASP_OK && closed == ASP_OK ? 0 : 1;
}
```

包内 `sample/aspctl.cpp` 展示了全部命令。安装 Visual Studio 2022 的桌面 C++ 工作负载和 Windows SDK 后，可从解压目录单独重建这个示例。

```powershell
cmake -S sample -B build -G "Visual Studio 17 2022" -A x64
cmake --build build --config Release
.\build\Release\aspctl.exe info
```

### 会话与回执

| 接口 | 调用约定 |
| --- | --- |
| `asp_abi`、`asp_error` | 获取接口版本和静态错误字符串。调用方不释放字符串。 |
| `asp_open`、`asp_info` | PID 传 0 自动选择，多个窗口时明确指定。游戏重启或窗口失效后重新打开。 |
| `asp_capture_view` | 返回本会话的只读 BGRA8 缓冲区。直接读取，调用方不能释放。下一次会话操作前用完。 |
| `asp_capture` | 复制到调用方的缓冲区，容量至少为 `width × height × 4` 字节。传 `nullptr, 0` 只取帧信息。空间不足时返回所需尺寸，原缓冲区保持不变。 |
| `asp_cancel`、`asp_close` | 会话在创建线程使用和关闭。另一个线程可调用 `asp_cancel` 取消当前操作。先等待调用结束、停掉取消线程，再关闭。不要和关闭或卸载 DLL 并发。 |

第一帧需要创建 D3D11 和 WGC 资源。持续截图请复用会话。帧时间为系统相对时间的微秒值，像素从左上角开始，每行 `stride` 字节。两种截图接口均等待新帧、丢弃排队旧帧，超时参数为 1 到 5000 毫秒。窗口改变尺寸后让调用方重新获取宽高。读取一帧不要求游戏失焦。

`AspReceipt` 包含开始和结束帧号、页面、耗时和位标记。返回非零时也要检查标记，尤其是已经发出过操作的情况。

| 标记 | 含义 |
| --- | --- |
| `ASP_SENT` | 已投递输入或已尝试调用按钮。出现不确定结果时先检查现场。 |
| `ASP_RELEASED` | 键盘抬起消息已投递，或虚拟手柄已读回中立状态。 |
| `ASP_VERIFIED` | 页面目标已经连续两帧确认。不会把移动、转向或普通按钮调用自动判为生效。 |
| `ASP_ALREADY` | 初始就在目标页，未发输入。 |
| `ASP_SYSTEM_PAD` | 本次操作使用了系统级虚拟手柄。 |
| `ASP_CAPTURE_RELEASED` | 游戏收到手柄激活通知后获得了鼠标捕获，已请求取消且核对释放。 |
| `ASP_POINTER_HANDLED` | 对端接受了本次指针操作，页面效果仍需业务核实。 |
| `ASP_WINDOW_MESSAGES` | 坐标发送走原生窗口消息，没有游戏侧控件回执。 |

`ASP_WRONG_PAGE` 表示当前页不支持该操作。`ASP_UNVERIFIED` 表示未确认目标页。`ASP_RESULT_UNKNOWN` 或任何带 `ASP_SENT` 的失败均需回读画面，避免重复操作。关闭时如有设备清理错误也会报告。除线程错误或会话忙以外，已关闭的句柄不可再次使用。

## UI 操作

- `asp_select_tab` 支持图像、声音和控制页。按识别到的起点选 Q 或 E，跨两页时逐页确认。画质菜单、提示框和不支持的页面不会触发盲切。当前页面识别按 1280×720 中文界面校准。其他尺寸仍能取原始帧、发送指定键和查询可访问按钮。
- `asp_key` 发送 1 至 2000 毫秒的定向按键。支持字母、数字、四个方向、空格、回车、Tab、退格和 Esc。它不检查业务场景，由调用方判断页面。没有系统键鼠兜底。
- `asp_open_settings` 仅在已识别的登录页查询齿轮，复查 48×48 按钮、位置和页面后调用一次默认动作，再验证设置页。已在受支持的设置页时不重复触发。
- `asp_probe_button` 单点查询 Slate 暴露的 MSAA 按钮，坐标单位为客户区物理像素。`asp_invoke_button` 接收上次查询返回的矩形，重新核对角色、可用性、位置、大小，调用一次默认动作。两者都不遍历整棵树。控件重叠时可能返回底层按钮，调用方还需检查前后画面。该接口和 XY 指针相互独立。

### 可选的无障碍启动

`asp_prepare` 独立运行。窗口按键、设置标签切换和截图均不需要这一步。以下只读命令不会修改游戏。

```powershell
$game = 'D:\game\SilverPalaceLauncherCN\Silver Palace'
.\bin\asp_prepare.exe --check $game
```

如果需要可访问按钮且返回 `ASP_NO_PROVIDER`，在下一次正常启动前关闭游戏、保留官方启动器，再显式运行下面的工具。此前客户端做整页无障碍遍历时曾退出，单点接口的可用性也取决于游戏版本。

```powershell
.\bin\asp_prepare.exe --temporary $game
```

按提示从官方启动器正常启动，保持工具窗口打开。工具在 `Engine.ini` 的 `[ConsoleVariables]` 中临时添加 `Accessibility.Enable=1`。它会先备份，等待游戏窗口，启动完成、等待超时或按 Ctrl+C 后核对并恢复原始内容。已有冲突配置、外部修改或遗留 `Engine.ini.aura-backup` 时会停止。若进程被强制结束，先核对备份再恢复，避免覆盖新配置。工具不会自行启动或关闭游戏。

在登录页可用 `aspctl.exe probe 1238 220` 查询齿轮，用 `aspctl.exe settings` 打开并验证设置。返回 `ASP_NO_PROVIDER` 时仍可手动打开设置后使用 `tab`。

## 角色输入

**调用方需先确认角色处于可操作场景。** DLL 拦截已识别的登录、设置、菜单、提示、空白帧和未校准分辨率。`ASP_PAGE_UNKNOWN` 也可能是其他页面，无法据此断定已进入大世界。以下操作只报告输入和释放结果，实际位移、转向由业务侧另行核对。

- `asp_move` 发送一个 WASD 方向。横轴 -1、0、1 分别为左、中、右，纵轴正值为前进。
- `asp_move_path` 一次接收最多 128 段，总时长不超过 2000 毫秒。执行前校验整个序列，相邻方向共用的键保持按下。取消、无法取得画面或窗口位置变化时停止，并向原游戏窗口释放已按下的键。
- `asp_move_analog` 和 `asp_look` 分别控制手柄左右摇杆，轴值为 -32767 至 32767，正值为右和上。视角方向还受游戏的反转设置影响。

```cpp
// Already in a confirmed gameplay scene, with an open session.
AspMoveStep steps[] = {{0, 1, 200}, {1, 1, 120}, {1, 0, 100}};
AspReceipt receipt{};
auto result = asp_move_path(s, steps, 3, &receipt);
```

命令行的角色操作需要 `--world-confirmed`，例如 `aspctl.exe --world-confirmed path 0 1 200 1 1 120 1 0 100`。只有实际确认场景后才使用该选项。

### 可选手柄

默认不创建设备。需要本机已安装 ViGEmBus，且没有接入其他 XInput 手柄。完整版附带可选的 [ViGEmClient](https://github.com/nefarius/ViGEmClient) 和 MIT 许可证，核心包不含此组件。SDK 不安装驱动。

1. 传入可信本地 `ViGEmClient.dll` 的绝对路径调用 `asp_pad_connect`。控制器首次连接等待约 2.7 秒。按照 [XInput 摇杆死区](https://learn.microsoft.com/en-us/windows/win32/xinput/getting-started-with-xinput#dead-zone)验证中心位置，连续三次读数需一致，按钮和扳机需为零。释放时核对回到本次连接的中心。游戏自己的摇杆死区可能不同。
2. `asp_pad_button` 支持 A、B、LB、RB、方向键及 LT、RT。首次按键可能只切换设备模式。必须先回读页面再决定下一步。
3. `asp_pad_disconnect` 复位并断开。会话关闭时也会清理。虚拟手柄对系统可见，其他程序或 Steam 映射可能响应。切换前台应用不会主动中断手柄输入。对桌面隔离有严格要求时只使用默认窗口接口。

## 构建与测试

在仓库根目录执行 `.\native\silver_city\build.ps1`。使用 Visual Studio 2022 x64、Windows SDK 和 CMake 3.23 以上版本。脚本先编译并运行 CTest，再按安装清单生成 `dist/silver_city` 下的 ZIP 和 SHA-256 文件。默认生成 `core`。用 `-ViGEmClient '完整路径\ViGEmClient.dll'` 加入经指纹核对的可选组件，生成 `sdk`。两者均不需要 Python。

原生测试使用本地测试窗口和合成帧。可用 `-ReplayDirectory` 指定已有的私有回放样本。自动测试不向真实游戏发输入，不访问游戏账号，不改游戏设置。实机验收程序 `asp_live` 独立编译，不随 SDK 分发。它仅在明确指定 PID 和图像设置页时运行，临时遮挡游戏，检查切页回执和窗口状态。

接口依据见 [Windows Graphics Capture](https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createforwindow)、[窗口按键消息](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-keydown)、[应用激活通知](https://learn.microsoft.com/en-us/windows/win32/winmsg/wm-activateapp)和[取消捕获通知](https://learn.microsoft.com/en-us/windows/desktop/winmsg/wm-cancelmode)。
