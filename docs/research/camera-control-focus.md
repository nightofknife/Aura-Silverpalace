# 镜头控制入口与前台限制调查

2026-12-15 · WindowsClient Shipping · UE 5.4.1 · 客户端 1.0.0.26

**结论。** 当前客户端里，已确认的最低层 Lua 可见视角输入入口是
`USPInputHubSystem::SimulateLookInput_CPP`；游戏窗口失焦时它不会改变相机，
`MOVE` 不受同一限制。镜头实际姿态由 `USPCameraGameSystem` 提供，但当前
Lua/UE 反射层的镜头相关方法只有读取和重置标记，没有找到已验证的后台镜头设置
入口。下面的调用链、实测结果和未完成项供后续从 native 层继续。

## 调用链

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

## 实测结果

以下“前台”均指游戏窗口获得系统前台；失焦测试时 Edge 处于前台、游戏仍在主世界。

1. **最低层输入仍受前台限制。** 游戏失焦时直接调用
   `CPPInputHubSystem:SimulateLookInput_CPP(0, 0.2, false)` 和
   `(0, 0.2, true)`，调用返回成功，但相机 yaw/pitch 均没有变化。桥接 `LOOK`
   也走同一路径；游戏在前台时该路径可以带动镜头。焦点门槛因此位于 native
   输入消费侧，不在 Lua 包装或桥接协议层。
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

## 未完成项

调查期间客户端进程退出，桥接管道随之消失。以下候选尚未做运行态验证：

- 通过 `APlayerController:SetInputMode(FInputModeGameOnly)` 或
  `SetFocusToGameViewport` 类入口重新授予视口焦点后，再调用
  `SimulateLookInput_CPP`。客户端二进制中存在相关焦点字符串，但本次没有确认
  Lua 绑定和实际效果。
- 通过 GM/dispatch 路径执行 `DebugSetRelativeRotation`，确认它是否只控制
  调试相机。
- native 层继续：hook/绕过输入消费路径的前台判断，或定位
  `USPCameraGameSystem` 内部视图旋转状态并直接写入。现有公开绑定没有给出
  setter。

## 输入层补充

- 在本机 1.0.0.26 的批量实测中，正常层（`override=0`）在同一帧内多次
  `SimulateLookInput` 调用可以累加；覆盖层（`override=1`）在同帧多次调用时
  表现为只保留最后一次。该行为属于游戏输入层，桥接不负责合并或缓冲输入。
- 原始 `LOOK` 的单请求吞吐约为每秒 120 次。桥接命令本身不保存时长、
  不按帧调度、不自动清零；任何节拍或曲线都要由外部流程实现。
- 游戏在大世界失焦时 `MOVE` 仍能驱动角色，`LOOK` 仍受前台限制。
