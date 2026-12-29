# 在白银之城 Win64 测试构建中接入 AuraPointer

适用于能编译客户端工程的团队。本包提供 UE 模块源码、C ABI 1 的 x64 依赖和验收工具。Windows DLL 与命令行已编译。UE 模块尚未在目标工程编译，后台坐标点击和拖动仍待真机正向验收。现有公开发行版没有注册此接收端。

## 客户端构建

1. 把包内完整的 `ue/AuraPointer` 交给游戏工程维护方，纳入受控测试工程的 `Plugins`。目录必须包括 `Source`、`AuraPointer.uplugin` 和 `ThirdParty/AuraSilver`。只复制仓库里的源码会缺少原生依赖。
2. 在测试工程启用 `AuraPointer`，为它独占预留 Slate 虚拟用户槽位 7 和指针 1。用项目匹配的引擎、工具链和项目目标编译 Win64 独立客户端。核对 UnrealBuildTool 已编入运行时模块，并把 `AuraSilverPalace.dll` 随目标一同打包。不要把接收端加入公开构建。
3. 在上述构建启动时选择 `-AuraPointer`，需要事件日志时另加 `-AuraPointerTrace`。开关只由已编入的模块读取。启用日志的构建应先出现 `Module started`，随后在游戏视口就绪后出现 `LogAuraPointer` 的 `ready pid=… hwnd=… abi=1 slot=7 pointer=1`。只有两种回调都注册完成才记录就绪。重建窗口后以最新的就绪记录为准。

当前接收端在本地窗口线程执行，仅限隔离测试环境。能向该窗口发消息的本地进程可能发送指针事件。协议只接受坐标事件与命中查询。结束验收时退出该测试构建，模块关闭时注销接收端。

## 绑定真机

在工具目录运行下列 PowerShell 命令。把当前就绪日志的十进制进程号、窗口号填入变量。示例坐标只对应已核对的 1280×720 国服声音页。前两条命令只读，不会点击。

```powershell
$gamePid = Read-Host 'ready pid'
$gameWindow = Read-Host 'ready hwnd'
$target = @('--pid', $gamePid, '--receiver-hwnd', $gameWindow)
& .\bin\aspctl.exe @target pointer
if ($LASTEXITCODE -ne 0) { throw '接收端未就绪，停止' }
& .\bin\aspctl.exe @target hit 1207 251
```

游戏在前台或后台均可操作，请勿最小化。工具须有向目标发送消息的权限，输出应包含 `receiver=1 route=receiver` 和 `input_privilege_ok=1`。`foreground` 只反映当时的焦点。绑定失败时不会寻找别的窗口。接收端专用会话仅提供状态、命中、点击和拖动，画面由游戏方的实机取帧通道核对。原有 Shipping 客户端适用普通 `aspctl capture`，不带 `--receiver-hwnd`。

| 现象 | 检查位置 |
| --- | --- |
| 没有模块启动日志 | 核对启用日志的测试目标、模块是否编入、启动开关。 |
| 已启动但没有就绪日志 | 核对视口、窗口线程、虚拟用户和命中注册错误。 |
| `-27` | 所选窗口没有被识别的接收端，未发送坐标。 |
| `-30` | 有接收端，缺少命中查询回调。 |
| `-8` | 权限不匹配，绑定或发送阶段被拒绝。 |
| `-5` | 进程或窗口已变化。重新核对客户端身份。 |

## 验收标准

逐项观察实际界面，不要把下面的动作串成无人确认的连续命令。

1. 在 1280×720 登录页核对齿轮的 `hit 1238 220`。有按钮路径、未阻塞、未捕获且没有拖放时，才用同一组绑定参数执行一次 `click 1238 220`。以实际进入设置页为通过条件。
2. 在声音页先确认音乐音量为 10，核对 `hit 1207 251` 命中滑杆且指针空闲。执行一次 `drag 1207 251 1186 251 460`。以拖动中可见位移且松开后稳定为 9 作为通过条件。仅在确认变为 9 且滑杆仍可操作时反向拖回，再确认恢复到 10。
3. 两次都检查 `pointer_handled=1`、`window_messages=0`、`released=1`，独立复核前台窗口、系统光标和界面变化。不能以命中、捕获或消息已送达代替控件实际响应。没有明确回执时停止，不自动改用系统键鼠、手柄或窗口消息。

引擎依据为 Epic 的 [UE 5.4 插件说明](https://dev.epicgames.com/documentation/en-us/unreal-engine/plugins-in-unreal-engine?application_version=5.4)和[第三方库打包说明](https://dev.epicgames.com/documentation/en-us/unreal-engine/integrating-third-party-libraries-into-unreal-engine?application_version=5.4)。
