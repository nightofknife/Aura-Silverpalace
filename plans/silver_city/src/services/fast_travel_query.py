"""PC world pins. Use the game's existing map selection and Quick Move button only."""
from . import umg_query

# Neither map visibility nor the loaded icon determines unlock. A distant
# unlocked pin and a locked pin can both have IconID=7 and bUnlock=true.
_POINTS = """
local sp=_SP
local modules=sp.ModuleManager.CurrentModule.SubModules
local lm=modules.LocationPointModule
local tp=lm and lm.SubSystems.TeleportPoint
local ts=modules.TransmitSystem and modules.TransmitSystem.SubSystems.TransmitSystem
local enums=sp.DataManager.DataEnumTypeConfig
if not tp or not ts or not lm.bInitializeOver or not tp.UnlockedTeleportPointList
 or not tp.TeleportPointInstTable or not enums.TeleportPointState
 or enums.TeleportPointState.Unlocked~=1 or enums.TeleportPointState.Locked~=0
 or enums.FunctionalNPCType.TeleportPoint~=106 or enums.MapTagType.Teleport~=16
 then return 'X/catalog' end
local function idle()
 return ts.bTransmitting==false and ts._frame_PushRequest==false
  and type(ts._pending_requests)=='table' and not next(ts._pending_requests)
end
local function point(id,block)
 local row=tp.TeleportPointInstTable[id]
 if not row or row.ID~=id or row.Type~=106 or row.TemplateID~=241406001
  or row.MapID~=block or row.POITaskID~=0 or lm:IsDefaultTeleportPoint(id)
  or lm:GetMapIDFromTransmitPoint(id,106)~=block then return end
 local cfg=tp.TeleportPointTemplateTable[row.TemplateID]
 if not cfg or cfg.ID~=row.TemplateID or cfg.CostID or cfg.CostCount or cfg.CostItemID
  or cfg.Cost or cfg.IsFree==false then return end
 local state=lm:GetTeleportPointState(id)
 local check=lm:CheckTransmitPointUnLockState(id,106)
 local item=tp.UnlockedTeleportPointList[id]
 if state==0 and check==false and item==nil then return 0 end
 if state~=1 or check~=true or type(item)~='table' or item.ID~=id or item.MapID~=block
  or item.Type~=row.Type or item.TemplateID~=row.TemplateID then return end
 local transform=lm:GetTransformFromTransmitPoint(id,106)
 if not transform or not transform.Translation or not transform.Rotation then return end
 local p,q=transform.Translation,transform.Rotation
 local yaw=math.deg(math.atan(2*(q.W*q.Z+q.X*q.Y),1-2*(q.Y*q.Y+q.Z*q.Z)))
 return 1,p.X,p.Y,p.Z,yaw
end
"""

_LIST = """
local normal=sp.WorldStateSystem:GetCurrentWorldState()==UE.EWorldState.EWS_Normal
local ready=normal and idle() and lm:IsInPOITaskRegion()==false
local results={ready and 'ready' or 'busy'}
for _,pair in ipairs(ids)do
 local id=pair[1]
 local ok,s,x,y,z,yaw=pcall(point,id,pair[2])
 if not ok or s==nil then results[#results+1]=id..',?'
 elseif s==0 then results[#results+1]=id..',0'
 else results[#results+1]=string.format('%d,1,%.4f,%.4f,%.4f,%.4f',id,x,y,z,yaw)end
end
return table.concat(results,'|')
"""

# Loading may temporarily remove the entire HUD. Never interpret that as arrival.
_WORLD = """
if not idle() or sp.WorldStateSystem:GetCurrentWorldState()~=UE.EWorldState.EWS_Normal
 or lm:IsInPOITaskRegion()~=false or sp.UIManager.bErrorPanelShow then return 'wait' end
local main=false
for _,p in ipairs(panels)do
 if p.kind=='UMG_BottomPopupPanel_C' and not emptyPopup(p) then return 'wait' end
 if p.kind=='UMG_MainUIController_C' then main=true
 elseif readOnly and p.kind=='UMG_ExecutionMark_C' then
  local v=p.widget:GetVisibility()
  if v~=3 and v~=4 then return 'wait' end
 elseif p.kind~='UMG_Common_BottomPlayerInfo_C' and p.kind~='UMG_Common_ToastArea_C'
  and p.kind~='UMG_BottomPopupPanel_C' and p.kind~='UMG_CommonUIController_C'
  and p.kind~='UMG_BattleDynamicUI_NumberPop_C' and p.kind~='WBP_MainUI_WidgetBlur_C'
  and p.kind~='UMG_TouchWidget_C' then return 'wait' end
end
return main and 'world' or 'wait'
"""

_MAP = """
local screen,detail
if not idle() or lm:IsInPOITaskRegion()~=false or sp.UIManager.bErrorPanelShow then return 'X/busy' end
for _,panel in ipairs(panels)do
 local k=panel.kind
 if k=='UMG_BottomPopupPanel_C' and not emptyPopup(panel) then return 'X/popup' end
 if k=='UMG_BigMap_C' and not screen then screen=panel
 elseif k=='UMG_BigMap_Common_Popup_C' and not detail then detail=panel
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BottomPopupPanel_C' and k~='UMG_CommonUIController_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='WBP_MainUI_WidgetBlur_C'
  and k~='UMG_MainUIController_C' and k~='UMG_TouchWidget_C' then return 'X/blocked' end
end
if not screen then return 'wait' end
local vm=modules.BigMapSubModule.ViewModel
local a=vm:GetWidgetLuaObjectByUserWidget(screen.widget)
if not a or not a.bIsShow or a.bInLoading or a.bOnControllerFadeInAnimationEndCalled~=true
 or a.BigMapSys.IsInAnimation or a.BigMapSideMgr.bLoading then return 'wait' end
if a.WorldID~=100 then return 'X/world' end
local sys=a.BigMapSys
local selection=sys.CurrentSelectTags
if not detail and not a.bTagSelected and not next(selection) then
 if step=='inspect' then return 'map' end
 if step~='select' then return 'wait' end
elseif step=='select' then return 'X/selection'
elseif not detail or not a.bTagSelected then return 'wait' end
local tag=modules.MapSubModule:GetTagData(100,16,id)
if not tag or tag.MapID~=100 or tag.TagType~=16 or tag.TagID~=id
 or tag.SubRegionID~=block then return 'X/identity' end
if step~='inspect' then
 local s,x,y,z=point(id,block)
 if s~=1 then return 'X/locked' end
 if tag.bUnlock~=true then return 'X/hidden' end
 if math.abs(x-px)>0.5 or math.abs(y-py)>0.5 or math.abs(z-pz)>0.5 then return 'X/spawn' end
end
"""


def _line(src):
    data = ("E 900 " + " ".join(src.splitlines()) + "\n").encode("utf8")
    if len(data) > 32768:
        raise ValueError("Fast travel query too large")
    return data


def _ids(pair):
    i, block = pair
    if type(i) is not int or not 0 < i < 2**31 or type(block) is not int or block // 10**9 != 100:
        raise ValueError("Invalid main world pin")
    return f"{i},{block}"


def catalog(ids):
    if not 1 <= len(ids) <= 48:
        raise ValueError("Invalid pin count")
    pairs = ",".join("{" + _ids(pair) + "}" for pair in ids)
    return _line("local ids={" + pairs + "} " + _POINTS + _LIST)


def world(*, read_only=False):
    # An inert post-combat marker may remain attached. It can never authorize
    # opening the map, choosing a destination or submitting a transfer.
    flag = "local readOnly=true " if read_only is True else "local readOnly=false "
    return _line(flag + _POINTS + umg_query._ROOT + umg_query._EMPTY_POPUP + _WORLD)


# A remote marker may have no clickable widget yet. The game's map jump
# resolves its side panel. Neither branch activates the travel button.
_SELECT = """
if sys:CanTagClick(tag)~=true then return 'X/not_selectable' end
if tag.IconID==8 then
 sys:OnClickTag(tag)
else
 sys:TryJumpToTag(100,16,id)
end
return 'selected'
"""

_SIDE = """
local pick=selection[1]
if not pick or #selection~=1 or pick.TagID~=id or pick.TagType~=16 or pick.TagInfo~=tag
 then return 'X/selection' end
local w=vm:GetWidgetLuaObjectByUserWidget(detail.widget)
if not w or not w.bIsShow or w.bOnControllerFadeInAnimationEndCalled~=true then return 'wait' end
if not w.WidgetInfo or w.WidgetInfo.WidgetName~='UMG_BigMap_Teleport'
 or w.WidgetBP~=detail.widget or w.TagInfo~=tag or w.ControllerID~=a.BigMapSideMgr.OpeningControllerID
 then return 'X/panel' end
if step=='inspect' then return 'pin' end
local layer,kind,instance=detail.layer,detail.kind,detail.name
local paths={{'Btn_Right'}}
"""

_QUICK_MOVE = """
local primary=find(selected.widget,paths[1])
if not primary or primary:GetClass():GetName()~='UMG_Common_Btn_Primary_Light_C' then return 'X/button' end
local verifiedClearHit=true
local expected=hex('快速移动')
"""


def panel(pin, step):
    """Only the submit form contains a click. Selection can only open one pin's side panel."""
    from .interaction_landing import _xyz
    if step not in ("inspect", "select", "ready", "submit") or not _xyz(pin.spawn_cm):
        raise ValueError("Invalid pin operation")
    ids = _ids((pin.id, pin.block_id))
    pos = ",".join(f"{float(x):.4f}" for x in pin.spawn_cm)
    head = f"local id,block={ids} local px,py,pz={pos} local step='{step}' "
    src = head + _POINTS + umg_query._ROOT + umg_query._EMPTY_POPUP + _MAP
    if step == "select":
        return _line(src + _SELECT)
    if step == "inspect":
        return _line(src + _SIDE)
    src += _SIDE + umg_query._RESOLVE + _QUICK_MOVE
    # The panel scan checked all popup containers, including layers below
    # this button. Keep the ordinary bounds and occlusion checks as well.
    src += umg_query._BUTTON_LABEL + umg_query._BOUNDS_ALLOW_EMPTY_POPUP
    return _line(src + (" button.OnClicked:Broadcast() return 'submitted'" if step == "submit" else " return 'ready'"))
