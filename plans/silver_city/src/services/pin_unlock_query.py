"""Read-only checks on the existing PC world and its ordinary teleport NPCs."""
from . import fast_travel_query as travel

_PLAYER = """
local sp=_SP
local mode=sp.WorldStateSystem:GetCurrentWorldState()
if mode==UE.EWorldState.EWS_Fight then return 'combat' end
local f=sp.GetSPGameSystem(UE.USPCharacterInfoFacade.StaticClass())
local battle=sp.GetSPGameSystem(UE.USPEnterExitBattleSystem.StaticClass())
if not f or not battle then return 'X/player' end
if f:GetIsInFight() or battle:IsInBattleProcess() then return 'combat' end
if mode~=UE.EWorldState.EWS_Normal or battle:IsRoleTransitioning()~=false
 or f:GetIsInFight()~=false or battle:IsInBattleProcess()~=false then return 'X/world' end
local ok,pawn=f:GetCurrentCharacterPawnID()
local alive,hp=f:GetCharacterHealthInfo()
local ctx=sp.CameraSystem.cppCameraSystem
local gs=UE.UGameplayStatics
if not ok or type(pawn)~='number' or pawn<=0 or not alive or not hp or hp<=0 or not ctx
 or gs.GetCurrentLevelName(ctx,true)~='SP_OW_Main' or gs.IsGamePaused(ctx)~=false
 then return 'X/player' end
"""

PLAYER = travel._line(_PLAYER + "return tostring(pawn)")

# Compare the live ordinary NPC inventory with the atlas, including locked NPCs.
# The fast travel catalog separately checks the fee and the three unlock signals.
CATALOG = travel._line(travel._POINTS + """
local rows={}
for id,r in pairs(tp.TeleportPointInstTable) do
 if type(r.MapID)=='number' and r.MapID//1000000000==100 and r.Type==106
  and r.TemplateID==241406001 and r.POITaskID==0 and not lm:IsDefaultTeleportPoint(id) then
  if id~=r.ID or #rows>=48 or not r.Position then return 'X/catalog' end
  rows[#rows+1]=string.format('%d,%d,%.3f,%.3f,%.3f',id,r.MapID,r.Position.x,r.Position.y,r.Position.z)
 end
end
return table.concat(rows,'|')
""")


def local_state(pin):
    """A streamed NPC may have a copy of its catalog row. Verify identity and XYZ."""
    ids = travel._ids((pin["id"], pin["block_id"]))
    return travel._line(f"local id,block={ids} " + travel._POINTS + """
local state=point(id,block)
if state==nil or not idle() then return 'unknown' end
if tp.CurrentLiveTeleportPointObjects[id]~=true then return 'unloaded' end
local api=modules.FunctionalNPCModule
local system=api.SubSystems.FunctionalNPC
local npc=system.FunctionalNPCInstances[id]
if not npc or npc.ID~=id or not npc.InstanceData or not npc.InstanceData.Position
 or npc.bIsCreatedOver~=true or npc.bIsLoadedOver~=true or npc.bHide~=false
 then return 'unloaded' end
local data,row=npc.InstanceData,tp.TeleportPointInstTable[id]
local function same(a,b)
 return type(a)=='number' and type(b)=='number' and math.abs(a-b)<=2
end
local pos=data.Position
if data.ID~=id or data.MapID~=block or data.TemplateID~=row.TemplateID
 or data.Type~=row.Type or data.POITaskID~=row.POITaskID or not row.Position
 or not same(pos.x,row.Position.x) or not same(pos.y,row.Position.y)
 or not same(pos.z,row.Position.z) then return 'mismatch' end
local h=npc.InteractingObjectHandle
if not h or h.bMarkedAsDestroy~=false or h.InteractingObjectTemplateID~=241406001
 or h.InteractingObjectTypeID~=241406001
 or not same(h.SpawnLocationX,pos.x) or not same(h.SpawnLocationY,pos.y) then return 'mismatch' end
local instance=h.InteractingObjectInstanceID
if type(instance)~='number' or instance<=0 or api:GetInteractingObjectInstanceID(id)~=instance
 or system:GetInteractObjectInstanceIDByNPCInstanceID(id)~=instance then return 'mismatch' end
return table.concat({id,state,instance},',')
""")
