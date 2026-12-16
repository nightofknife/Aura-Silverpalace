"""PC walk selection through the game's input and character-info systems.

Both callers hold the session and window operation locks. A reply confirms
dispatch only. Confirm the actual gait on fresh movement-component readings.
"""
from __future__ import annotations

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io
from .info_hook_backend import _flatten_lua

# The input system selects the mode used at the next start. The facade
# applies it to the current movement, even when standing still. Resolve
# both game systems and validate their types before making either change.
_SET_WALK = r"""
local want = __WALK__
local sp = rawget(_G, "_SP")
if type(sp) ~= "table" or not sp.OwningGameInstance or type(sp.GetSPGameSystem) ~= "function" then
  return "unavailable"
end
local ctx = sp.CameraSystem and sp.CameraSystem.cppCameraSystem
local gs = UE.UGameplayStatics
if not ctx or gs.IsGamePaused(ctx) or gs.GetCurrentLevelName(ctx, true) ~= "SP_OW_Main" then
  return "blocked"
end
local p = gs.GetPlayerCharacter(ctx, 0)
local pc = gs.GetPlayerController(ctx, 0)
if not p or not pc or gs.GetPlayerPawn(ctx, 0) ~= p or not p:IsLocallyControlled()
  or not p:IsPlayerControlled() or pc.bShowMouseCursor or pc:IsMoveInputIgnored() then
  return "blocked"
end
local move = p.CharacterMovement
if not move or not move:IsMovingOnGround() or not move:IsWalking() then return "blocked" end
local mgr = UE.USPGameSystemManager.Get(sp.OwningGameInstance)
local cls = UE.USPCharacterInfoFacade.StaticClass()
local ic = UE.USPPostureInputBehaviorSystem.StaticClass()
if not mgr or not cls or not ic then return "unavailable" end
local facade = mgr:GetGameSystem(cls)
local input = sp.GetSPGameSystem(ic)
if not facade or not facade:IsA(cls) or facade:GetClass() ~= cls
  or type(facade.GetCharacterWalkMode) ~= "function"
  or type(facade.SetCharacterWalkMode) ~= "function" then return "unavailable" end
if not input or not input:IsA(ic) or input:GetClass() ~= ic
  or type(input.SelectWalk) ~= "function"
  or type(input.ClearSelectedWalk) ~= "function" then return "unavailable" end
local current = facade:GetCharacterWalkMode()
if type(current) ~= "boolean" then return "unknown" end
if current == want then return "unchanged" end
if want then input:SelectWalk() else input:ClearSelectedWalk() end
local selected = facade:GetCharacterWalkMode()
if type(selected) ~= "boolean" then return "unknown_after_selection" end
if selected ~= want then facade:SetCharacterWalkMode(want) end
return "requested"
"""

_REQUESTS = {
    gait: ("E 120 " + _flatten_lua(_SET_WALK.replace("__WALK__", value)) + "\n").encode("ascii")
    for gait, value in (("walk", "true"), ("run", "false"))
}


def request_gait(pid: int, gait: str) -> None:
    """Submit an explicit setting once. Never toggle on uncertain delivery."""
    if type(gait) is not str or gait not in _REQUESTS:
        raise TargetRuntimeError("movement_invalid", "Expected walk or run.")
    reply = bridge_io.exchange(
        pid, _REQUESTS[gait], operation="set_gait", kind="movement", timeout_ms=250, mutating=True
    )
    result = reply.get("result")
    if reply.get("ok") is True:
        if result in ("requested", "unchanged"):
            return
        if result in ("blocked", "unavailable", "unknown"):
            raise TargetRuntimeError(
                "movement_gait_unavailable", "Walk mode cannot be set in the current state.",
                {"requested": gait, "reason": result},
            )
    raise TargetRuntimeError(
        "input_result_unknown", "Walk-mode request was not acknowledged.",
        {"requested": gait, "reason": reply.get("reason") or "invalid_reply"},
    )
