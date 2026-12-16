# 后台镜头转向与实机验收

2026-12-15 · WindowsClient Shipping · UE 5.4.1 · 客户端 1.0.0.26

**游戏失焦时可以转动镜头。** 在 1280×720 键鼠大世界，Alt 快捷栏收起时，已有 `LOOK` 可以控制水平角和俯仰角。按住 Alt 展开快捷栏后，同样的请求仍能收到成功回执，镜头却不再转动。释放 Alt 后恢复。早期试验没有记录快捷栏状态，无法判断当时每次失败的具体原因。

## 调用方式

保持游戏在后台、未最小化，使用有权访问本地桥接的终端。已有 `pointer_006` 服务即可，无需切换服务或重启游戏。[配置](../../plans/silver_city/config.yaml)中的 `runtime.input.windows.background_camera` 控制是否启用。自检中的 `input.camera.ok` 和 `capabilities.relative_look` 只说明输入通道可用。实际转向还会检查大世界与相机姿态。

下面是 [Aura 任务](../../plans/silver_city/tasks/background_camera.yaml)的三个独立示例，使用 PowerShell 7.3+。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python cli.py run silver_city tasks:background_camera.yaml --inputs '{"mode":"relative","yaw":-40,"pitch":6}'
& $python cli.py run silver_city tasks:background_camera.yaml --inputs '{"mode":"absolute","yaw":90,"pitch":-12}'
& $python cli.py run silver_city tasks:background_camera.yaml --inputs '{"mode":"point","x":136485.52,"y":32538.64}'
```

| 模式 | 水平方向 | 俯仰角 |
| --- | --- | --- |
| `relative`，默认 | 相对转角，按给定正负方向转，单次最多一圈 | 相对转角 |
| `absolute` | 转到给定世界朝向，走较短方向 | 绝对角度 |
| `point` | 按角色当前位置朝向世界 XY。每次采样重算 `atan2(y - 角色Y, x - 角色X)`，单位从弧度换成度 | 绝对角度，目标高度不参与计算 |

角度以度为单位，yaw 向右为正，pitch 向上为正。省略 pitch 会保持初始俯仰。前两种模式至少提供一个角度。坐标以厘米为单位，水平距离小于 1 cm 时不计算方向。当前相机模式可能限制俯仰范围，例如早期实测上限为 +35°。超出实际可达范围会停止并报错。

导航代码可以复用一个已打开的 `SilverCitySession`。这样每个路点都能直接读取回执，无需多次启动 CLI。

```python
from plans.silver_city.src.services.camera_controller import Turn

def face_waypoint(session, x_cm, y_cm):
    return session.turn_camera(Turn(mode="point", x=x_cm, y=y_cm, tolerance=.35))
```

适配器也接入了通用 `look_delta(dx, dy)` 和 `look_hold(vx, vy, duration_ms=..., tick_ms=...)`。这两个接口沿用屏幕坐标，默认向右、向下为正。前者每个逻辑单位为 1°，乘配置中的轴缩放。后者使用 −1 到 +1 的轴强度，按指定时间发送，回读实际转角。需要指定终点时用 `turn_camera`。

## 回执和停止条件

- 在 `run.detail.final_result.user_data.camera` 查看 `before`、`after`、`delta_yaw`、`delta_pitch`、`yaw_error` 和 `pitch_error`。误差取目标减实测，水平角跨 ±180° 时连续累计。[控制器](../../plans/silver_city/src/services/camera_controller.py)每批最多发 8 次输入，根据实测响应修正后续输入。最后一次输入后等待平滑运动结束，再比较连续两次读数。只有两轴都满足误差和漂移条件才返回 `verified: true`。
- 默认每轴容差 `tolerance=0.35`，可选 0.05° 到 3°。控制器默认 `timeout_ms=12000`，可选 500 到 30000 毫秒。计时不含进程启动和首次画面识别。等待输入回执、停止与清理也可能增加总耗时。
- [窗口检查](../../plans/silver_city/src/services/background_camera.py)用 WGC 识别右下角 Tab 和右上角键位提示。看到展开的 Esc、F1，且用户没有按住实体 Alt 时，默认只向目标窗口轻按一次 Alt，确认收起再转动。设置 `auto_release_alt=false` 可禁止自动收起。展开状态无法解除时返回 `camera_alt_active`，无法确认大世界时返回 `camera_world_unconfirmed`。未验证其他分辨率、改键和手柄界面。
- 游戏切到前台、窗口位置或大小改变、服务切换、任务取消、姿态丢失、卡住或超时会中止。运行中暂停会使本次转向失效，恢复后需按最新姿态重算。输入结果未知时不重发。清理仅将镜头两轴归零，保留独立的移动输入。若清零也未获确认则报 `camera_stop_unknown`。跟路程序须单独管理急停和移动释放。

## 实机结果

保持同一个游戏窗口失焦，水平轴强度分别取 +0.5、−0.5，各输入 12 次。三组仅改变 Alt 状态。详见[实测数据](background-camera-observations.json)。

| 键鼠快捷栏 | 向右变化 | 向左变化 |
| --- | ---: | ---: |
| 收起 | +4.3125° | −4.3125° |
| 按住 Alt 展开 | 0° | 0° |
| 释放 Alt 后收起 | +4.125° | −4.3125° |

另一次以后台按键保持展开状态，关闭自动收起时任务返回 `camera_alt_active`，允许自动收起后实测转动 +6.805°、−2.014°。通用 `look_delta(9, 3)` 实测 +9.022°、−3.007°。`look_hold(-.6, -.3, duration_ms=220, tick_ms=16)` 实测 −5.850°、+1.560°。

下表为独立启动三次正式 CLI 任务的结果。每次结束后另行等待 500 毫秒并回读姿态，三次均无继续漂移。

| 操作 | 水平变化 | 俯仰变化 | 最终水平误差绝对值 | 控制器用时 | 含 CLI 启动及退出 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 左转 40°、抬头 6°，跨 ±180° | −39.915° | +6.001° | 0.085° | 1.57 s | 7.80 s |
| 对准水平距离 10 m 的 XY | +99.817° | −11.001° | 0.098° | 2.76 s | 9.08 s |
| 按绝对角度恢复最初视角 | −63.408° | +4.800° | 0° | 2.19 s | 8.89 s |

三次任务中角色坐标与朝向保持不变。共 1,835 次桌面状态采样，游戏处于前台、鼠标位置改变、鼠标被游戏捕获和鼠标活动范围改变均为 0 次。未发送系统键鼠输入。游戏服务构建和代次在测试前后相同。

[离线回归](../../tests/test_silver_camera.py)覆盖移动中的目标方向重算、转角跨界、不同延迟及增益、卡住、取消、窗口变化和异常清理。另做的 1,200 组模拟中，限时 20 s 有 32 组超时，限时 30 s 有 11 组超时，均为 30 帧且每次满轴转动约 0.2° 的低速样本。其余样本停下半秒后均在 0.35° 内。上表为角色静止时的结果。后续[后台移动任务](background-movement.md)已实测边走边转相对角度，行进中连续追踪世界路点仍待验证。

## 早期调查记录

### 调用链

- 输入系统子模块：`_SP.ModuleManager:GetSubModule("InputSystem")`。
  其 `SubSystems.InputSystem` 表持有 `CPPInputHubSystem`（`USPInputHubSystem`）：
  ```lua
  local ins = _SP.ModuleManager:GetSubModule("InputSystem").SubSystems.InputSystem
  ins.CPPInputHubSystem:SimulateLookInput_CPP(pitch, yaw, override)
  ```
  现有桥接的 `LOOK` 走 `InputSystem:SimulateLookInput`，再落到这里。
- 镜头系统实例为 `_SP.CameraSystem.cppCameraSystem`（类 `USPCameraGameSystem`）。
  Lua 类表中与镜头相关的方法只有：
  `CameraSys_GetCameraLocationRotation_CPP`、`CameraSys_GetCameraViewRotation_CPP`、
  `MarkResetCameraRotation`。
- `UE.UGameplayStatics.GetPlayerCameraManager(world, 0)` 返回
  `ASPPlayerCameraManager`；其 `ViewTarget.Target` 是
  `ASPCameraManagerProxyActor`，actor transform 为单位值。当前 POV 位于
  `PlayerCameraManager.ViewTarget.POV`，由镜头系统填充，不是该 proxy actor 的
  actor transform。
- `ASPPlayerController` 暴露 `GetControlRotation` / `SetControlRotation`。
- 场景模块的 `NPCFlow` 子模块可以取得 `NPCFlowManager` 对象；该对象暴露
  `SetTempCameraTransform`，目标类为 `UNPCFlowManager`。

### 早期实测结果

以下“前台”均指游戏窗口获得系统前台；失焦测试时 Edge 处于前台、游戏仍在主世界。

1. **一次失焦测试中相机没有转动。** 游戏失焦时直接调用
   `CPPInputHubSystem:SimulateLookInput_CPP(0, 0.2, false)` 和
   `(0, 0.2, true)`，调用返回成功，但相机 yaw/pitch 均没有变化。桥接 `LOOK`
   也走同一路径。该次前台测试可带动镜头。后续的 Alt 对照已确认后台也能生效。
2. **`PlayerController:SetControlRotation` 没有形成有效覆盖。** 游戏失焦时
   调用 `pc:SetControlRotation(UE.FRotator(P, Y+2, R))` 后，在 250 ms 和
   750 ms 回读，`PlayerController:GetControlRotation()` 与相机 POV 都保持原值。
   该值会被镜头系统写回，不能作为独立控制入口。
3. **`USPCameraGameSystem` 没有公开 setter。** 其 Lua 类表、`PlayerCameraManager`
   的 `GetCameraRotation` 以及 `ASPCameraManagerProxyActor` 都没有可写入 POV 的
   公开方法；proxy actor 的 actor transform 与 POV 无关。
4. **`UNPCFlowManager:SetTempCameraTransform(FTransform)` 在普通大世界状态没有
   改变玩家相机。** 传入当前 POV 位置与 yaw+1° 的 transform 后，250 ms 和
   750 ms 回读仍未变化；该接口应只在 NPC 流程/scenario 的临时相机路径中生效，
   且没有找到 `ClearTempCameraTransform` 之类的清理入口。
5. **俯仰上限。** 另一次前台测试中，从 pitch≈-1.21° 请求上转时，相机停在
   pitch=+35.0°，实际只走了约 36.21°。若后续需要精确大角度上转，要把这个
   实测限位计入起点选择。具体规则以运行态再次验证为准。
6. **待验证的 GM/debug 候选。** GM 菜单数据里有
   `DebugSetRelativeRotation`（参数 Pitch、Yaw）和 `GMSetDefaultCameraRot`；
   `DebugSetRelativeRotation` 字符串也存在于客户端 exe。尚未验证它们作用于
   普通玩家相机还是调试/拍照相机，不应当作可用入口。

### 输入层补充

- 在本机 1.0.0.26 的批量实测中，正常层（`override=0`）在同一帧内多次
  `SimulateLookInput` 调用可以累加；覆盖层（`override=1`）在同帧多次调用时
  表现为只保留最后一次。该行为属于游戏输入层，桥接不负责合并或缓冲输入。
- 原始 `LOOK` 的单请求吞吐约为每秒 120 次。桥接命令本身不保存时长、
  不按帧调度、不自动清零；任何节拍或曲线都要由外部流程实现。
- 当前后台镜头任务使用正常层，按姿态回读调节输入。已有移动任务仍可独立使用 `MOVE`。
