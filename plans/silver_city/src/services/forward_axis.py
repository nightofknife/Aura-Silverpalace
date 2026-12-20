"""One PC forward axis. Only its maximum requests the mapped sprint action."""
from __future__ import annotations

from dataclasses import replace

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .info_hook_backend import _flatten_lua

PROFILE = "pc_forward_axis.v1"
WALK = 0.35
RUN = 0.90
SPRINT = 1.0
# PC .36: a nonzero value in the movement dead zone lets the walk stop
# begin before the input action is removed. A literal zero restores Run.
WALK_RELEASE = 0.01
WALK_RELEASE_MS = 100


def axis_command(command):
    """Adapt the route actor once. Raw axis callers may also give a scalar directly."""
    if command.right or command.forward < 0 or command.jump_id is not None:
        raise TargetRuntimeError("drive_invalid", "A forward route cannot strafe, reverse or jump.")
    value = command.forward
    if value:
        if command.sprint:
            value = SPRINT
        elif command.gait == "walk":
            value = WALK
        elif command.gait == "run":
            value = RUN
    return replace(command, forward=float(value), gait="keep", sprint=False)


class ForwardResponse:
    """Wait out a sprint that stays latched after the boost action was released.

    A run downshift can take two observations. A walk request that is
    repeated with sprint still active can carry the character through the
    entire braking window at 701 cm/s. In that case release the axis on
    the repeated request. Only resume from the latest command and feedback.
    """

    def __init__(self):
        self.boost = self.waiting = False
        self.lowered = None
        self.walk_pending = False
        self.releases = 0
        self.frames = 0
        self.release_until = None
        self.walk_releases = 0

    @property
    def braking(self):
        return self.release_until is not None

    def can_finish_walk(self, observed, held):
        return observed == "walk" and (self.braking or WALK_RELEASE < held <= WALK)

    def apply(self, cmd, observed, ms, *, held=0.):
        cmd = axis_command(cmd)
        # A new command takes priority. Never start an axis from rest or
        # soften a sprint neutralization, emergency stop or device handoff.
        if cmd.forward or observed != "walk":
            self.release_until = None
        elif self.can_finish_walk(observed, held):
            if not self.braking:
                self.release_until = ms + WALK_RELEASE_MS
                self.walk_releases += 1
            if ms < self.release_until:
                return replace(cmd, forward=WALK_RELEASE)
            self.release_until = None
        previous_walk = self.walk_pending
        self.walk_pending = cmd.forward == WALK and observed == "sprint"
        if cmd.forward == SPRINT:
            self.boost, self.waiting, self.lowered = True, False, None
        elif self.boost:
            if self.lowered is None:
                self.lowered = ms
            elif observed in ("run", "walk"):
                self.boost = self.waiting = False
            elif (observed == "sprint" and not self.waiting and
                  (ms - self.lowered >= 110 or (previous_walk and self.walk_pending))):
                self.waiting = True
                self.releases += 1
            if self.waiting and cmd.forward:
                self.frames += 1
                return replace(cmd, forward=0.)
        return cmd


# Find the existing MoveForward binding. Never create a mapping, change a
# key profile or simulate a physical key. Stop must also work after UI takeover.
_AXIS = r"""
local op = "__OP__"
local sp = rawget(_G, "_SP")
local ctx = sp and sp.CameraSystem and sp.CameraSystem.cppCameraSystem
local gs = UE.UGameplayStatics
if not ctx or not gs then return "unavailable" end
local pc = gs.GetPlayerController(ctx, 0)
if not pc then return "unavailable" end
local cl = UE.UEnhancedInputLocalPlayerSubsystem.StaticClass()
local sub = UE.USubsystemBlueprintLibrary.GetLocalPlayerSubSystemFromPlayerController(pc, cl)
if not sub or not sub:IsA(cl) or type(sub.StopContinuousInputInjectionForAction) ~= "function" then
  return "unavailable"
end
if op ~= "stop" then
  if gs.IsGamePaused(ctx) or gs.GetCurrentLevelName(ctx, true) ~= "SP_OW_Main"
      or pc.bShowMouseCursor or pc:IsMoveInputIgnored() then return "blocked" end
  local p = gs.GetPlayerCharacter(ctx, 0)
  if not p or gs.GetPlayerPawn(ctx, 0) ~= p or not p:IsLocallyControlled()
      or not p:IsPlayerControlled() then return "blocked" end
  if type(sub.StartContinuousInputInjectionForAction) ~= "function"
      or type(sub.UpdateValueOfContinuousInputInjectionForAction) ~= "function" then
    return "unavailable"
  end
end
local lib = UE.UEnhancedInputLibrary
local wasSprint, sprint = __PREVIOUS__, __SPRINT__
local mappings = sub:GetAllPlayerMappableActionKeyMappings()
local axis, boost, issue = nil, nil, nil
for i = 1, mappings:Length() do
  local b = mappings:Get(i)
  local id = tostring(lib.GetMappingName(b))
  if id == "MoveForward" then
    local a = b.Action
    if not a or a.ValueType ~= UE.EInputActionValueType.Axis2D
       or UE.UKismetSystemLibrary.GetObjectName(a) ~= "IA_LeftStickAxis" then issue = "mismatch"
    elseif axis and axis ~= a then issue = "ambiguous"
    else axis = a end
  elseif (sprint or wasSprint) and id == "LK_Key_LeftShift" then
    local a = b.Action
    if not a or a.ValueType ~= UE.EInputActionValueType.Boolean
       or UE.UKismetSystemLibrary.GetObjectName(a) ~= "IA_LeftShift" then issue = "mismatch"
    elseif boost and boost ~= a then issue = "ambiguous"
    else boost = a end
  end
end
local function stop(a, mapping)
  if a then sub:StopContinuousInputInjectionForAction(a)
  else sub:StopContinuousInputInjectionForPlayerMapping(mapping) end
end
if op == "stop" then
  local ok = not wasSprint or pcall(stop, boost, "LK_Key_LeftShift")
  stop(axis, "MoveForward")
  if not ok or issue or not axis or (wasSprint and not boost) then return "release_unknown" end
  return "stop"
end
if issue then return issue end
if not axis or ((sprint or wasSprint) and not boost) then return "unmapped" end
local v = lib.MakeInputActionValueOfType(0.0, __FORWARD__, 0.0, axis.ValueType)
local h = sprint and lib.MakeInputActionValueOfType(1.0, 0.0, 0.0, boost.ValueType)
if not v or (sprint and not h) then return "invalid" end
local function start(a, value)
  sub:StartContinuousInputInjectionForAction(a, value, UE.TArray(UE.UInputModifier), UE.TArray(UE.UInputTrigger))
end
if wasSprint and not sprint then stop(boost, "LK_Key_LeftShift") end
if op == "start" then start(axis, v)
else sub:UpdateValueOfContinuousInputInjectionForAction(axis, v) end
if sprint and not wasSprint then start(boost, h) end
return op
"""
_TEMPLATE = _flatten_lua(_AXIS)


class ForwardAxis:
    """Owned by the drive's pipe lock. An uncertain start still needs a stop."""

    def __init__(self, pid):
        self.pid = pid
        self.value = 0.0
        self.active = self.sprinting = False

    def set(self, value):
        from . import bridge_io

        if type(value) not in (float, int) or not 0 <= value <= 1:
            raise TargetRuntimeError("movement_invalid", "Expected a forward axis in [0, 1].")
        if (not value and not self.active) or (value and value == self.value):
            return
        op = "stop" if not value else ("update" if self.active else "start")
        sprint = value == SPRINT
        lua = (
            _TEMPLATE.replace("__OP__", op)
            .replace("__FORWARD__", repr(float(value)))
            .replace("__PREVIOUS__", str(self.sprinting).lower())
            .replace("__SPRINT__", str(sprint).lower())
        )
        # Arm cleanup before the first possible write, including a lost acknowledgement.
        previous = self.active, self.sprinting
        self.active = True
        self.sprinting = self.sprinting or sprint
        reply = bridge_io.exchange(
            self.pid, ("E 140 " + lua + "\n").encode("ascii"),
            operation="forward_" + op, kind="movement", timeout_ms=280, mutating=True,
        )
        result = reply.get("result") if reply.get("ok") is True else None
        if result == op:
            self.active, self.sprinting, self.value = bool(value), sprint, value
            return
        code = "movement_stop_unknown" if op == "stop" else "input_result_unknown"
        if op != "stop" and result in ("blocked", "unavailable", "unmapped", "mismatch", "ambiguous", "invalid"):
            self.active, self.sprinting = previous
            code = "movement_axis_unavailable"
        raise TargetRuntimeError(code, "Forward axis was not confirmed.", {"operation": op, "reason": result})
