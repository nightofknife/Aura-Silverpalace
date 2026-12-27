"""Read-only downward support checks for local stairs. No actor or map changes."""
from math import isfinite

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io


_FLOOR = r"""
local sp=rawget(_G,'_SP')
local ctx=sp and sp.CameraSystem and sp.CameraSystem.cppCameraSystem
local gs,ks,V=UE.UGameplayStatics,UE.UKismetSystemLibrary,UE.FVector
if not ctx or not gs or not ks or gs.GetCurrentLevelName(ctx,true)~='SP_OW_Main'
 or sp.WorldStateSystem:GetCurrentWorldState()~=UE.EWorldState.EWS_Normal
 or gs.IsGamePaused(ctx) then return 'X/world' end
local me=gs.GetPlayerCharacter(ctx,0)
if not me or me~=gs.GetPlayerPawn(ctx,0) or not me:IsPlayerControlled()
 or not me:IsLocallyControlled() or not me.CharacterMovement:IsMovingOnGround() then return 'X/player' end
local body=me:K2_GetActorLocation()
local hh=me.CapsuleComponent:GetScaledCapsuleHalfHeight()
local pos={X=body.X,Y=body.Y,Z=body.Z-hh}
local function read()
 local Q=UE.EObjectTypeQuery
 local types=UE.TArray(Q)
 types:Add(Q.WorldStatic)
 local ignored=UE.TArray(UE.AActor)
 ignored:Add(me)
 local result={}
 local function trace(v)
  local x,y,z=v[1],v[2],v[3]
  if (x-pos.X)^2+(y-pos.Y)^2>2500^2 or math.abs(z-pos.Z)>1300 then return 'far' end
  local h=UE.FHitResult()
  local col=UE.FLinearColor(0,0,0,0)
  local ok,out=ks.LineTraceSingleForObjects(ctx,V(x,y,z+95),V(x,y,z-145),types,false,ignored,
   UE.EDrawDebugTrace.None,h,true,col,col,0.0)
  if type(ok)~='boolean' then ok,out=out,ok end
  if ok==false then return 'miss' end
  if ok~=true then return 'no_flag' end
  local hit=out or h
  local p,n=hit.ImpactPoint,hit.ImpactNormal
  if not p or not n then return 'no_point' end
  if math.abs(p.X-x)>1 or math.abs(p.Y-y)>1 then return 'off' end
  return string.format('%.2f,%.4f',p.Z,n.Z)
 end
 for _,v in ipairs(@ROWS@) do result[#result+1]=trace(v) end
 return table.concat(result,'|')
end
local ok,res=pcall(read)
if ok then return res end
return 'X/unavailable'
"""


def check_support(pid, generation, points, check):
    """Check the player's feet first, then at most 24 local static surfaces per read."""
    if not points or type(generation) is not int:
        raise TargetRuntimeError("navigation_landing_unverified", "No bound stair samples.")
    for start in range(0, len(points), 24):
        check()
        batch = points[start:start+24]
        data = "{" + ",".join("{%.2f,%.2f,%.2f}" % tuple(p) for p in batch) + "}"
        source = " ".join(_FLOOR.replace("@ROWS@", data).splitlines())
        reply = bridge_io.exchange(pid, ("E 540 " + source + "\n").encode("ascii"), operation="stair_support",
                                   kind="environment", timeout_ms=950, mutating=False)
        if (reply.get("ok") is not True or reply.get("pid", pid) != pid
                or reply.get("generation", generation) != generation):
            raise TargetRuntimeError("navigation_landing_unverified", "No current stair observation.")
        check()
        payload = reply.get("result")
        rows = payload.split("|") if isinstance(payload, str) else []
        if len(rows) != len(batch):
            raise TargetRuntimeError("navigation_landing_unverified", "Incomplete stair observation.")
        for index, (p, row) in enumerate(zip(batch, rows), start):
            try:
                z, normal = map(float, row.split(","))
            except ValueError as exc:
                raise TargetRuntimeError("navigation_landing_unverified", "Missing stair support.",
                                         {"point_cm": list(p)}) from exc
            if not (isfinite(z) and .95 <= normal <= 1.001 and abs(p[2]-z) <= (15 if index == 0 else 8)):
                raise TargetRuntimeError("navigation_landing_unverified", "Unexpected stair support.",
                                         dict(point_cm=list(p), z_cm=z, normal_z=normal))
