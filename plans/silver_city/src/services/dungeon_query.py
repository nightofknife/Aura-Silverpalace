"""PC detective guide and dungeon entrances. Only the submitted form can use Quick Move."""
from . import umg_query as umg


def _line(src):
    data = ("E 850 " + " ".join(src.splitlines()) + "\n").encode("utf8")
    if len(data) > 32768:
        raise ValueError("Dungeon query too large")
    return data


def _id(n):
    if type(n) is not int or not 0 < n < 2**31:
        raise ValueError("Invalid dungeon identifier")
    return str(n)


_PANELS = umg._ROOT + umg._EMPTY_POPUP + """
local sp=_SP
local modules=sp.ModuleManager.CurrentModule.SubModules
local gs,ctx=UE.UGameplayStatics,sp.CameraSystem.cppCameraSystem
local lm=modules.LocationPointModule
local ts=modules.TransmitSystem and modules.TransmitSystem.SubSystems.TransmitSystem
if not ctx or not ts or ts.bTransmitting~=false or ts._frame_PushRequest~=false
 or type(ts._pending_requests)~='table' or next(ts._pending_requests) then return 'wait' end
if gs.GetCurrentLevelName(ctx,true)~='SP_OW_Main' or gs.IsGamePaused(ctx)~=false
 or not lm or lm:IsInPOITaskRegion()~=false or sp.UIManager.bErrorPanelShow then return 'X/world' end
local views={UMG_MainUIController_C='hud',UMG_DetectiveGuideUI_MainPanel_V2_C='guide',
 UMG_Dungeon_Popup_New_C='reward',UMG_Dungeon_Settlement_Victory_C='victory',
 UMG_BigMap_C='map',UMG_BigMap_Common_Popup_C='side',UMG_DungeonLevelSelectUI_Main_V2_C='levels'}
local page={}
for _,p in ipairs(panels) do
 local k=p.kind
 local slot=views[k]
 if slot then
  if page[slot] then return 'X/ambiguous' end
  page[slot]=p
 elseif p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading'
  or k=='UMG_DungeonLevelSelectUI_Popup_V2_C' or k=='UMG_MiddleUpPop_AdventureLevelUp_C' then return 'wait'
 elseif k=='UMG_BottomPopupPanel_C' then
  if not emptyPopup(p) then return 'X/popup' end
 elseif k=='UMG_ExecutionMark_C' and p.layer=='CanvasPanel_LayerInScene' then
  local v=p.widget:GetVisibility()
  if v~=3 and v~=4 then return 'X/blocked' end
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_CommonUIController_C' and k~='UMG_TouchWidget_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='WBP_MainUI_WidgetBlur_C' then return 'X/blocked' end
end
local function visible(x)
 return x and x:IsVisible() and x:GetRenderOpacity()>0 and x:GetIsEnabled()
end
local function controller(mod,w)
 local vm=mod and mod.ViewModel
 local obj=vm and vm:GetWidgetLuaObjectByUserWidget(w)
 if obj and obj.WidgetBP==w and obj.bIsShow and obj.bOnControllerFadeInAnimationEndCalled
  and visible(w) then return obj end
end
local function title(w)
 return tostring(w.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText())
end
local function loc(id) return tostring(sp.LocalizeUtil.GetLocalizeText(id)) end
local rep=modules.RepeatableDungeonSystem
"""

_BASE = _PANELS + " if page.reward or page.victory then return 'X/blocked' end "

_WORLD = _BASE + """
if page.map or page.side or page.levels then return 'X/page' end
local p=page.guide
if not p then
 if not page.hud then return 'wait' end
 local pc=gs.GetPlayerController(ctx,0)
 if sp.WorldStateSystem:GetCurrentWorldState()~=UE.EWorldState.EWS_Normal or not pc
  or pc.bShowMouseCursor~=false or pc:IsMoveInputIgnored()~=false then return 'wait' end
end
"""

LANDING = _line(_WORLD + " return p and 'wait' or 'world'")

# Opening the guide or an interaction menu can recenter the Windows pointer
# even with no foreground change. Keep the existing controller in cursor mode
# only during this world-to-menu handoff. World controls reset the flag each frame.
MENU_CURSOR = _line("""
local sp=_SP
local gs,ctx=UE.UGameplayStatics,sp.CameraSystem.cppCameraSystem
if not ctx or gs.GetCurrentLevelName(ctx,true)~='SP_OW_Main' or gs.IsGamePaused(ctx)~=false
 then return 'X/world' end
local pc=gs.GetPlayerController(ctx,0)
local state=sp.WorldStateSystem:GetCurrentWorldState()
local mode=sp.ModuleManager.CurrentModule.SubModules.InputSystem:GetCurrentInputState()
if state==5 and mode==19 then return 'switching' end
local menu=state==9 and mode==13
if not pc or not menu and (state~=UE.EWorldState.EWS_Normal or (mode~=1 and mode~=19))
 then return 'X/context' end
if pc.bShowMouseCursor==false then pc.bShowMouseCursor=true end
return menu and 'menu' or 'world'
""")

_GUIDE = _WORLD + """
if not p then
 local inp=modules.InputSystem
 local map=inp.SubSystems.InputSystem.ActionNameToLogicKeyByInputStateMap[inp:GetCurrentInputState()]
 local f2=UE.ELogicKey.LK_Key_F2
 if not map or not f2 or f2<=0 or map.OpenDungeon~=f2 then return 'X/binding' end
 return 'world'
end
local w=p.widget
local a=controller(modules.DetectiveGuide,w)
if not a or not a.TabSelectIndex or page.hud then return 'wait' end
if owner and a.ControllerID~=owner then return 'X/changed' end
local sys=a.DetectiveGuideSystem
local idx=a:GetIndexBySystemFunctionType(109)
local cfg=sys:GetSystemFunctionTypeConfig(109)
if not idx or a.SystemFunctionTypeList[idx]~=109 or not cfg or cfg.SubModuleName~='DetectiveGuideDungeon'
 or loc(cfg.TransID)~='历练' then return 'X/tab' end
if a.SystemFunctionTypeList[a.TabSelectIndex]~=sys:GetCurShownSystemFunctionType() then return 'wait' end
"""

INSPECT = _line("local owner=nil " + _GUIDE + """
if a.TabSelectIndex==idx then return 'book|'..a.ControllerID end
return 'guide|'..a.ControllerID
""")


def open_book(owner):
    return _line("local owner=" + _id(owner) + " " + _GUIDE + """
if a.TabSelectIndex==idx then return 'X/changed' end
a:JumpToTabUseIndex(idx)
return 'opened'
""")


_BOOK = _GUIDE + """
if a.TabSelectIndex~=idx or title(w)~='历练' or w.Slot_Main:GetChildrenCount()~=1 then return 'wait' end
local book=controller(modules.DetectiveGuide,w.Slot_Main:GetChildAt(0))
if not book or not book.SlotPlayWidget or not book.WidgetBP.Slot_Play
 or book.WidgetBP.Slot_Play:GetChildAt(0)~=book.SlotPlayWidget then return 'wait' end
local c=controller(modules.DetectiveGuideDungeon,book.SlotPlayWidget)
if not c or not c.bIsTabLoadedFinish or not c.TabIDList or not c.TabInfoMap then return 'wait' end
local d=c.DungeonSystem
local function available(tab,gid)
 return d:IsDungeonTabUnLock(tab)==true and d:IsDungeonGroupUnLock(gid)==true
  and rep:IsDungeonGroupUnlock(gid)==true
end
local function encode(s)
 return (s:gsub('.',function(ch)return string.format('%02x',string.byte(ch))end))
end
"""


def catalog(owner):
    return _line("local owner=" + _id(owner) + " " + _BOOK + """
local rows={'catalog',c.ControllerID}
for _,tab in ipairs(c.TabIDList) do
 local info=c.TabInfoMap[tab]
 if not info then return 'wait' end
 local cfg=info.DungeonTabConfig
 if info.IsTop==false and cfg.bHidden==false and cfg.ID==tab then
  local name=encode(loc(cfg.TabName))
  for _,gid in ipairs(info.DungeonGroupIDList or {}) do
   local g=d:GetDungeonGroupConfig(gid)
   if not g or g.ID~=gid or #rows>=66 then return 'X/catalog' end
   if g.bHidden==false then
    rows[#rows+1]=table.concat({tab,gid,name,encode(loc(g.DungeonGroupName)),
     available(tab,gid) and 1 or 0,rep:IsWorldDungeonUnlock(gid)==true and 1 or 0},',')
   end
  end
 end
end
if #rows==2 then return 'wait' end
return finish(rows)
""")


def _target(entry):
    return ("local tab,gid,expectedName=" + _id(entry.tab_id) + "," + _id(entry.group_id)
            + ",'" + entry.name.encode().hex() + "' ")


_CHOOSE = """
local i=c:GetTabIndexByTabID(tab)
local info=c.TabInfoMap[tab]
local g=d:GetDungeonGroupConfig(gid)
if c.ControllerID~=sheet or not i or c.TabIDList[i]~=tab or not info or info.IsTop~=false
 or info.DungeonTabConfig.ID~=tab or info.DungeonTabConfig.bHidden~=false or not g or g.ID~=gid
 or g.bHidden~=false or encode(loc(g.DungeonGroupName))~=expectedName
 or rep:GetDungeonTabIDByGroupID(gid)~=tab then return 'X/changed' end
if not available(tab,gid) or rep:IsWorldDungeonUnlock(gid)~=true then return 'X/locked' end
local pos
for j,id in ipairs(info.DungeonGroupIDList) do
 if id==gid then
  if pos then return 'X/ambiguous' end
  pos=j
 end
end
if not pos then return 'X/changed' end
"""

_CARD = """
if c.CurSelectTabIndex~=i or d:GetCurDungeonTabID()~=tab or not c.CurDungeonGroupIDList
 or c.CurDungeonGroupIDList[pos]~=gid then return 'wait' end
local view=c:GetCurActiveUniFallView()
local e=c.EntryControllerList[pos]
if not visible(view) or not e or view:GetListItems()~=#c.CurDungeonGroupIDList then return 'wait' end
if e.DungeonGroupID~=gid or e.DungeonGroupConfig.ID~=gid or e.ParentController~=c
 or e.DungeonSystem~=d then return 'X/changed' end
local layer,kind,instance=p.layer,p.kind,p.name
""" + umg._RESOLVE + """
local z=e.WidgetBP
if not z then return 'scroll' end
local class=z:GetClass():GetName()
local button
if class=='UMG_DetectiveGuideUI_Common_List_Slot_V2_C' then button=z.Btn_Level
elseif class=='UMG_DetectiveGuideUI_Dungeon_Monster_Slot_V2_C' then button=z.Btn_Click
else return 'X/card' end
if not visible(z) or not visible(button) or button:GetVisibility()~=0 or not visible(z.Text_Name)
 or not visible(z.Text_Go) then return 'wait' end
if hex(tostring(z.Text_Name:GetText()))~=expectedName or tostring(z.Text_Go:GetText())~='前往'
 then return 'X/label' end
local bound=0
for _,h in ipairs(e.HandleList) do
 local ev=sp.DelegateEntry.EventIDTable[h]
 if ev and ev.LuaObject==e and ev.Callback==e.OnButtonClicked_Btn_Enter then bound=bound+1 end
end
if bound~=1 then return 'X/delegate' end
local vx,vy,vw,vh=rect(view)
local bx,by,bw,bh=rect(button)
if bw<=0 or bh<=0 or vw<=0 or vh<=0 then return 'wait' end
if bx<vx-1 or by<vy-1 or bx+bw>vx+vw+1 or by+bh>vy+vh+1 then return 'scroll' end
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP


def card(owner, sheet, entry, step):
    src = ("local owner,sheet=" + _id(owner) + "," + _id(sheet) + " " + _target(entry)
           + _BOOK + _CHOOSE)
    if step == "category":
        return _line(src + """
if c.CurSelectTabIndex~=i then d:SelectTabByID(tab) end
return 'selected'
""")
    if step == "scroll":
        return _line(src + """
if c.CurSelectTabIndex~=i or d:GetCurDungeonTabID()~=tab or c.CurDungeonGroupIDList[pos]~=gid
 then return 'X/changed' end
local view=c:GetCurActiveUniFallView()
if not visible(view) then return 'X/view' end
view:SetScrollOffset(pos-1)
return 'scrolled'
""")
    if step == "ready":
        return _line(src + _CARD + " return 'ready'")
    if step == "go":
        return _line(src + _CARD + " button.OnClicked:Broadcast() return 'going'")
    raise ValueError("Unknown dungeon step")


_MAP_SIDE = """
if not page.map or not page.side then return 'wait' end
local mod=modules.BigMapSubModule
local a=controller(mod,page.map.widget)
local side=controller(mod,page.side.widget)
if not a or not side or a.bInLoading or a.BigMapSys.IsInAnimation or a.BigMapSideMgr.bLoading
 or not a.bTagSelected then return 'wait' end
local selection=a.BigMapSys.CurrentSelectTags
local pick=selection[1]
local tag=side.TagInfo
"""

# Both world activities and dungeons use free, dedicated teleport points.
_TRAVEL_POINT = """
local tp=lm.SubSystems.TeleportPoint
local row=tp.TeleportPointInstTable[id]
if not row or row.ID~=id or row.MapID~=tag.SubRegionID or row.Type~=106
 or row.TemplateID~=241406002 or row.POITaskID~=0
 or lm:GetMapIDFromTransmitPoint(id,106)~=row.MapID or lm:CheckTransmitPointUnLockState(id,106)~=true
 then return 'X/point' end
local cfg=tp.TeleportPointTemplateTable[row.TemplateID]
if not cfg or cfg.ID~=row.TemplateID or cfg.CostID or cfg.CostCount or cfg.CostItemID
 or cfg.Cost or cfg.IsFree==false then return 'X/cost' end
local transform=lm:GetTransformFromTransmitPoint(id,106)
local dest=transform and transform.Translation
if not dest then return 'X/spawn' end
local stamp=string.format('map|%d|%d|%d|%d|%.4f|%.4f|%.4f|%.4f|%.4f|%.4f',a.ControllerID,
 side.ControllerID,tag.TagID,id,dest.X,dest.Y,dest.Z,tag.LocationX,tag.LocationY,tag.LocationZ)
local layer,kind,instance=page.side.layer,page.side.kind,page.side.name
"""


# Some cards open the difficulty screen immediately. Never press its challenge button.
_DESTINATION = _BASE + """
if page.guide or page.hud then return 'wait' end
if page.levels then
 if page.side or page.map or submit then return 'X/changed' end
 local w=page.levels.widget
 local a=controller(modules.DungeonLevelSelectUI,w)
 if not a or not a.IsOpenState then return 'wait' end
 local s=a.SysRepeatableDungeonsUI
 if s.CurDungeonGroupID~=gid or s.IsInDungeonFight~=false or title(w)~=name then return 'X/level' end
 return 'levels'
end
""" + _MAP_SIDE + """
if a.WorldID~=100 or #selection~=1 or not pick or not tag or tag.MapID~=100
 or (tag.TagType~=8 and tag.TagType~=9) or pick.TagInfo~=tag
 or pick.TagID~=tag.TagID or pick.TagType~=tag.TagType
 or modules.MapSubModule:GetTagData(100,tag.TagType,tag.TagID)~=tag
 or side.WidgetName~='UMG_BigMap_Dungeon' or side.ControllerID~=a.BigMapSideMgr.OpeningControllerID
 or side.WorldDungeonGroupID~=gid or rep:GetDungeonTabIDByGroupID(gid)~=tab
 then return 'X/target' end
if side.bWorldDungeonUnlocked~=true or tag.bUnlock~=true or rep:IsWorldDungeonUnlock(gid)~=true
 or rep:IsDungeonGroupUnlock(gid)~=true then return 'X/locked' end
local id=side.TeleportPointID
""" + _TRAVEL_POINT + """
local paths={{'Btn_Right'}}
""" + umg._RESOLVE + """
local heading=selected.widget.TextBlock_Name
if not state(heading,selected.widget,false) or tostring(heading:GetText())~=name then return 'X/title' end
local primary=find(selected.widget,paths[1])
if not primary or primary:GetClass():GetName()~='UMG_Common_Btn_Primary_Light_C' then return 'X/button' end
local verifiedClearHit=true
local expected=hex('快速移动')
""" + umg._BUTTON_LABEL + umg._BOUNDS_ALLOW_EMPTY_POPUP


def destination(entry, *, submit=None):
    """Bind the final click to the same two controllers, selected tag, point and spawn."""
    src = _target(entry) + """
local name=expectedName:gsub('..',function(x)return string.char(tonumber(x,16))end)
"""
    if submit is None:
        return _line(src + " local submit=nil " + _DESTINATION + " return stamp")
    return _line(src + " local submit='" + submit.encode("ascii").hex() + "' " + _DESTINATION + """
if hex(stamp)~=submit then return 'X/changed' end
button.OnClicked:Broadcast()
return 'submitted'
""")
