# 白银之城 PC 后台手柄实测

2026-12-13 · 客户端 1.0.0.17 · Windows 窗口模式 · 客户区 1280×720

**实测游戏失焦且客户区被完全遮住时，手柄可以选中控件、确认、取消和调节设置。** 截图由 WGC 读取。控制路径使用游戏的手柄导航，能操作的范围受当前页面的焦点和可用按键限制。没有验证任意坐标点击、世界移动、镜头控制或原生最小化时输入。

## 实测过程

初始没有 XInput 手柄。使用已有 ViGEmBus 和项目虚拟环境中的 [vgamepad 0.2.0](https://pypi.org/project/vgamepad/0.2.0/) 创建临时 Xbox 360 手柄。未安装驱动，未重启游戏或启用无障碍，也未调用 Poco。测试只在登录界面的设置内进行。

| 条件 | Windows 读数 | 游戏画面 |
| --- | --- | --- |
| 后台首次接入，直接发 RB | 按下为 512，释放为 0 | 连续三次回读仍为图像页 |
| 前台对照 | RB、LB、方向下、LT、RT 可读 | 切到声音页并选中音乐音量，10 → 9 → 10 |
| 保持同一只手柄连接，游戏失焦 | LT、LB、方向上均可读 | 仍为声音页，音乐音量仍为 10 |
| 只向已绑定的游戏窗口发应用激活通知 | 真实前台保持不变 | 可切页、移动选中框，两次调节音量后均已还原 |
| 完全遮挡，从 Q/E 开始 | 激活后观察到游戏自身短暂取得捕获，释放后再输入 | 第一次 LB 切换到手柄模式，仍在声音页。看到 LT/RT 和选中框后第二次 LB 切到图像页 |
| 完全遮挡，正式 CLI 和会话接口 | CLI 按键释放并断开，会话结束后 4 个 XInput 槽均为空 | RB 切到声音页，方向下选中音乐音量，LT 调到 9，RT 恢复 10，LB 回图像页，A 展开画质选择，B 收起并保留“极致性能” |

正式 CLI 和会话联合测试用独立窗口覆盖游戏客户区，在输入前后用 72 个点检查遮挡。1,226 次采样中，前台窗口、游戏位置、系统光标位置、鼠标裁剪区域和游戏线程捕获状态都没有变化。

另一次专门验证首次切换。先向游戏窗口投递 E，确认声音页显示 Q/E。487 次采样中，启动阶段有 1 次记录到游戏主窗口获得鼠标捕获。代码确认释放后才发送 LB，回执为 `startup_capture_released: true`。随后 146 次采样没有再观测到捕获。整个测试未见前台、光标位置或裁剪范围变化。

采样不能排除采样间隙内的瞬时变化。脚本没有发送系统键盘或鼠标事件。测试准备时曾在后台还原游戏，结束后恢复了原来的最小化状态和窗口位置。正式手柄任务不会还原、置顶或移动游戏。

## 接入与限制

1. [任务参数和安装步骤](../../README.md#可选的后台手柄)中有命令行示例。每次调用显式传入 `allow_system_gamepad: true`。保留公共桥接对自动连接系统手柄的限制。
2. [手柄实现](../../plans/silver_city/src/services/background_gamepad.py)核对窗口、进程、权限、真实前台和已有控制器。存在 XInput 手柄时拒绝连接。准备阶段等待约 2.6 秒供游戏识别新设备。
3. 激活通知使用 [WM_ACTIVATEAPP](https://learn.microsoft.com/en-us/windows/win32/winmsg/wm-activateapp)。该通知可能让游戏恢复声音或短暂请求鼠标捕获。只有通知后游戏主窗口刚取得捕获时，才向它发一次 [WM_CANCELMODE](https://learn.microsoft.com/en-us/windows/desktop/winmsg/wm-cancelmode)，回读确认释放后再输入。不会取消原有捕获或其他窗口的捕获。捕获持续、前台切换或光标裁剪范围变化时中止。系统对后台窗口的捕获还受[可见区域限制](https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-setcapture)。
4. 每次按键核对 XInput 的按下与释放，以及 WGC 帧 ID 更新。退出时恢复停用通知、复位并断开手柄。若用户把游戏切到前台，停止输入，跳过停用通知。出现不确定结果时不会自动补按。
5. **虚拟手柄是系统级设备。** 其他支持手柄的程序也可能响应。使用前避开 Steam 等软件中的手柄转键鼠映射。实测过程未观察到光标移动，不能保证任意第三方映射都没有影响。

任务内连续操作时，可以在已打开的 `SilverCitySession` 上使用以下接口。示例中的两个判断函数由业务任务提供。只在同一个同步线程上使用手柄，界面不符就退出。不要把不确定的按键重复发送，也不要在手柄会话里长时间等待人工操作。

```python
with session.gamepad(allow_system_gamepad=True) as pad:
    if is_graphics_tab(session.capture().image):
        pad.tap("rb")
        if is_audio_tab_with_master_selected(session.capture().image):
            pad.tap("dpad_down")
```

按键回执里的 `startup_capture_released` 表示本次会话是否处理过游戏新建的鼠标捕获。`released` 表示手柄已回到中立状态。单键任务还会在确认设备断开后返回 `detached`。业务成功要另看选中框、数值或展开状态。

## 触控、VR 与 Poco

- 当前游戏窗口注册了触控。Windows 的 [WM_TOUCH](https://learn.microsoft.com/en-us/windows/win32/wintouch/wm-touchdown) 依赖系统提供的触点句柄。[触摸注入](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-injecttouchinput)面向当前会话的桌面，[精确式触摸板](https://learn.microsoft.com/en-us/windows/win32/input-precisiontouchpad/precision-touchpad-portal)提供手势相关接口。未验证出可直接指定被遮挡游戏控件的独立点击路径，未尝试向共享桌面注入触摸。
- 本机未发现已配置的 OpenXR 活动运行时。UE 的 [OpenXR 输入](https://dev.epicgames.com/documentation/en-us/unreal-engine/openxr-input-in-unreal-engine)需要应用映射动作，[Widget Interaction](https://dev.epicgames.com/documentation/unreal-engine/umg-widget-interaction-components-in-unreal-engine?lang=en-US) 需要游戏接入相应组件。没有找到这版客户端向外提供的 VR 控件操作入口。
- [Poco 采样](poco-capabilities.md)适合辅助区分页面。画质下拉菜单展开时，控件树统计不变。手柄确认后仍需通过 WGC 判断弹层和实际选中项。
