"""Handle a single informational world guide after the walk owner has released input."""
from __future__ import annotations

from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_camera, bridge_io, umg_query as ui
from .fast_travel_query import _line


_SCREEN = ui._ROOT + ui._EMPTY_POPUP + """
local sp=_SP
local modules=sp.ModuleManager.CurrentModule.SubModules
local ctx=sp.CameraSystem.cppCameraSystem
local gs=UE.UGameplayStatics
local mode=sp.WorldStateSystem:GetCurrentWorldState()
local hero=sp.GetSPGameSystem(UE.USPCharacterInfoFacade.StaticClass())
local combat=sp.GetSPGameSystem(UE.USPEnterExitBattleSystem.StaticClass())
if mode==UE.EWorldState.EWS_Fight or hero:GetIsInFight() or combat:IsInBattleProcess() then return 'combat' end
if hero:GetIsInFight()~=false or combat:IsInBattleProcess()~=false or combat:IsRoleTransitioning()~=false
 or gs.GetCurrentLevelName(ctx,true)~='SP_OW_Main' or sp.UIManager.bErrorPanelShow then return 'blocked' end
local ok,pawn=hero:GetCurrentCharacterPawnID()
local live,hp=hero:GetCharacterHealthInfo()
if not ok or type(pawn)~='number' or pawn<=0 or not live or not hp or hp<=0 then return 'blocked' end
local tip,main
for _,p in ipairs(panels) do
 if p.kind=='UMG_GuideTips_2K_C' then
  if tip then return 'blocked' end
  tip=p
 elseif p.kind=='UMG_MainUIController_C' then main=true
 elseif p.kind=='UMG_BottomPopupPanel_C' then
  if not emptyPopup(p) then return 'blocked' end
 elseif p.kind=='UMG_ExecutionMark_C' then
  local v=p.widget:GetVisibility()
  if v~=3 and v~=4 then return 'blocked' end
 elseif p.kind~='UMG_Common_BottomPlayerInfo_C' and p.kind~='UMG_Common_ToastArea_C'
  and p.kind~='UMG_CommonUIController_C' and p.kind~='UMG_TouchWidget_C'
  and p.kind~='UMG_BattleDynamicUI_NumberPop_C' and p.kind~='WBP_MainUI_WidgetBlur_C'
  then return 'blocked' end
end
if not main then return 'blocked' end
if not tip then
 if mode==UE.EWorldState.EWS_Normal and gs.IsGamePaused(ctx)==false then return 'world' end
 return 'wait'
end
if mode~=UE.EWorldState.EWS_Normal and (mode~=9 or modules.InputSystem:GetCurrentInputState()~=13)
 then return 'blocked' end
local layer,kind,instance=tip.layer,tip.kind,tip.name
"""

_ACK = ui._RESOLVE + """
local button,label,buttons=nil,nil,0
local count,seen=0,{}
local function inspect(x,depth)
 if not x or seen[x] or not x:IsVisible() then return true end
 count=count+1
 if depth>48 or count>500 then return false end
 seen[x]=true
 if x:IsA(UE.UButton:StaticClass()) and state(x,tip.widget,true,true) then buttons=buttons+1 end
 if x:GetClass():GetName()=='UMG_Common_Btn_Primary_Light_C' then
  local l=x:GetWidgetFromName('Text_Info')
  local b=x:GetWidgetFromName('Btn_ClickArea')
  if l and b and state(l,tip.widget,false) and b:IsA(UE.UButton:StaticClass()) then
   local visible,enabled=state(b,tip.widget,true,true)
   if visible and enabled then
    local text=tostring(l:GetText())
    if button or (text~='确定' and text~='知道了' and text~='我知道了') then return false end
    button,label=b,text
   end
  end
 end
 if x.WidgetTree and not inspect(x.WidgetTree.RootWidget,depth+1) then return false end
 if x.GetChildrenCount then
  for i=0,x:GetChildrenCount()-1 do if not inspect(x:GetChildAt(i),depth+1) then return false end end
 end
 return true
end
if not inspect(tip.widget,0) or not button or buttons~=1 then return 'blocked' end
""" + ui._BOUNDS_ALLOW_EMPTY_POPUP + """
local key=instance..'_'..pawn..'_'..hex(label)
"""


def guide_request(key=None):
    if key is None:
        return _line(_SCREEN + _ACK + "return 'guide|'..key")
    return _line(_SCREEN + _ACK + "if key~='" + ui.identifier(key) + "' then return 'changed' end "
                 "button.OnClicked:Broadcast() return 'ack'")


def resume_world(trip):
    """No generic confirm, Escape, F or repeated click, including on uncertain delivery."""
    pid = trip.session.target.binding.pid
    deadline = monotonic() + 6.
    prior, sent = None, False
    while monotonic() < deadline:
        trip.check()
        if (trip.session.target.binding.pid != pid or
                background_camera._status(pid)["generation"] != trip.generation):
            return False
        key = prior if prior and not sent else None
        if key:
            trip.check_keys()
        reply = bridge_io.exchange(pid, guide_request(key), operation="walk_guide", kind="umg",
                                   timeout_ms=1300, mutating=bool(key))
        if (reply.get("ok") is not True or reply.get("pid", pid) != pid
                or reply.get("generation", trip.generation) != trip.generation):
            return False
        result = reply.get("result")
        if result == "combat":
            raise TargetRuntimeError("navigation_combat", "Combat during a world guide.")
        if result == "world":
            return True
        if key:
            if result != "ack":
                return False
            sent = True
            trip.emit("guide_acknowledged")
        elif isinstance(result, str) and result.startswith("guide|"):
            if sent and result[6:] != prior:
                return False
            prior = ui.identifier(result[6:])
        elif result != "wait":
            return False
        sleep(.12)
    return False
