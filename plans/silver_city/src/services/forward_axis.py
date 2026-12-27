"""One PC forward axis. Only its maximum requests the mapped sprint action."""
from __future__ import annotations

from dataclasses import replace

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .info_hook_backend import _flatten_lua
from . import pc_gaits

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
    """Preserve forward through a downshift and soften the final walk release.

    The continuous host supports the measured Shift unlock. Older transports
    keep their original response to a latched sprint.
    """

    def __init__(self, *, continuous=False):
        self.continuous = pc_gaits.ForwardGaits() if continuous else None
        self.boost = self.waiting = False
        self.lowered = None
        self.walk_pending = False
        self.releases = 0
        self.frames = 0
        self.release_until = None
        self.walk_releases = 0
        self.run_latched_frames = 0
        self.requested_forward = 0.

    @property
    def braking(self):
        return self.release_until is not None

    def can_finish_walk(self, observed, held):
        return observed == "walk" and (self.braking or WALK_RELEASE < held <= WALK)

    def _held_command(self, cmd, observed, ms, held):
        # An explicit maximum or neutral command always wins. In particular a
        # Shift sequence already issued by FixedWalker must pass through once.
        gaits = self.continuous
        if cmd.forward not in (WALK, RUN):
            gaits.pending = None
            if cmd.forward != SPRINT:
                gaits.since = None
            elif held != SPRINT or gaits.since is None:
                gaits.since = ms
            return cmd
        # A transient sprint reading after lowering the axis is normal. Only
        # a confirmed long hold calls for unlocking Shift, never a zero axis.
        age = ms - gaits.since if held == SPRINT and gaits.since is not None else 0.
        target = pc_gaits.WALK if cmd.forward == WALK else pc_gaits.RUN
        output = gaits.dispatch_held(target, observed, held > 0, held == SPRINT, ms, age)
        if output != pc_gaits.SPRINT:
            gaits.since = None
        return replace(cmd, forward=(0., WALK, RUN, SPRINT)[output])

    def apply(self, cmd, observed, ms, *, held=0.):
        cmd = axis_command(cmd)
        self.requested_forward = cmd.forward
        if self.continuous is not None:
            cmd = self._held_command(cmd, observed, ms, held)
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
        if self.continuous is not None:
            return cmd
        previous_walk = self.walk_pending
        self.walk_pending = cmd.forward == WALK and observed == "sprint"
        if cmd.forward == SPRINT:
            self.boost, self.waiting, self.lowered = True, False, None
        elif self.boost:
            if self.lowered is None:
                self.lowered = ms
            elif observed in ("run", "walk"):
                self.boost = self.waiting = False
            elif (cmd.forward == WALK and observed == "sprint" and not self.waiting and
                  (ms - self.lowered >= 110 or (previous_walk and self.walk_pending))):
                self.waiting = True
                self.releases += 1
            if cmd.forward == RUN:
                # A new run request supersedes a walk brake, even before
                # the client confirms the old gait. Keep the camera command.
                self.waiting = False
                if observed == "sprint":
                    self.run_latched_frames += 1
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

    def __init__(self, pid, *, generation=None, check_binding=None):
        self.pid = pid
        self.generation = generation
        self.check_binding = check_binding
        self.stop_retries = 0
        self._stop_unconfirmed = False
        self.value = 0.0
        self.active = self.sprinting = False

    def _confirm_binding(self):
        from . import background_camera

        if type(self.generation) is not int or self.generation < 0 or self.check_binding is None:
            raise TargetRuntimeError("movement_stop_unknown", "Missing binding for forward release.")
        # Releasing owned actions also needs to work after Esc or a focus change.
        self.check_binding()
        current = background_camera._status(self.pid)
        if type(current.get("generation")) is not int or current["generation"] != self.generation:
            raise TargetRuntimeError("motion_target_changed", "Forward input service changed.")
        self.check_binding()

    def _stop(self, lua):
        """Only neutralization is idempotent. A start or update is never replayed."""
        from . import bridge_io

        reason = None
        for budget in (350, 750, 1100):
            if self._stop_unconfirmed:
                if self.generation is None:
                    break
                try:
                    self._confirm_binding()
                except TargetRuntimeError as exc:
                    reason = exc.code
                    if reason == "camera_unavailable":
                        continue
                    break
                self.stop_retries += 1
            self._stop_unconfirmed = True
            try:
                reply = bridge_io.exchange(
                    self.pid, (f"E {budget} " + lua + "\n").encode("ascii"),
                    operation="forward_stop", kind="movement", timeout_ms=budget + 180, mutating=True,
                )
            except TargetRuntimeError as exc:
                reason = exc.code
                if reason not in ("movement_unavailable", "input_result_unknown"):
                    break
                continue
            if (reply.get("pid", self.pid) != self.pid or self.generation is not None
                    and reply.get("generation", self.generation) != self.generation):
                reason = "motion_target_changed"
                break
            if reply.get("ok") is True and reply.get("result") == "stop":
                self._stop_unconfirmed = False
                self.active = self.sprinting = False
                self.value = 0.
                return
            reason = reply.get("reason") or reply.get("result") or "invalid_reply"
            if reason in ("mismatch", "ambiguous", "unmapped"):
                break
        raise TargetRuntimeError("movement_stop_unknown", "Forward release was not confirmed.",
                                 dict(operation="stop", reason=reason, retries=self.stop_retries))

    def set(self, value):
        from . import bridge_io

        if type(value) not in (float, int) or not 0 <= value <= 1:
            raise TargetRuntimeError("movement_invalid", "Expected a forward axis in [0, 1].")
        if value and self._stop_unconfirmed:
            raise TargetRuntimeError("movement_stop_unknown", "Forward release is still pending.")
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
        if op == "stop":
            return self._stop(lua)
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
        code = "input_result_unknown"
        if result in ("blocked", "unavailable", "unmapped", "mismatch", "ambiguous", "invalid"):
            self.active, self.sprinting = previous
            code = "movement_axis_unavailable"
        raise TargetRuntimeError(code, "Forward axis was not confirmed.", {"operation": op, "reason": result})
