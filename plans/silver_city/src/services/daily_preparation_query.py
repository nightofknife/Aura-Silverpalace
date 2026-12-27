"""World training UI. Resolve the current owner and the requested tier on each action."""
from dataclasses import dataclass

from . import dungeon_query as guide, umg_query as umg

PRICE = 30
TIERS = ("一阶", "二阶", "三阶", "四阶", "五阶", "六阶")


@dataclass(frozen=True)
class TrainingStage:
    tab: int
    category: str
    name: str


# IDs are dungeon groups, not SystemJumpID or positions in either scrolling list.
# Only these four tabs have the ordinary open-world entry and paid reward flow.
_TABS = (
    (3, "日常筹备", {
        20101: "实战锻炼", 20102: "动机分析", 20103: "资金筹集",
    }),
    (6, "潜质探索", {
        20601: "燃烧实验", 20602: "凝结实验", 20603: "电激实验", 20604: "重力实验",
        20605: "辐射实验", 20606: "纯化实验", 20607: "腐化实验",
    }),
    (5, "行装整顿", {
        20401: "狼王的狩猎", 20402: "督察的管制", 20403: "乱党的骚动", 20404: "滚石的炮火",
        20405: "异国的挑战", 20406: "骑士的决斗", 20407: "飞驰的灯影", 20408: "逃犯的计谋",
    }),
    (4, "手法积累", {
        20301: "英雄的道路", 20302: "护卫的刚韧", 20303: "凶手的执意",
        20304: "亡者的谕示", 20305: "救星的援手", 20306: "证人的裁决",
    }),
)
TRAINING = {gid: TrainingStage(tab, category, name)
            for tab, category, groups in _TABS for gid, name in groups.items()}
STAGES = {gid: stage.name for gid, stage in TRAINING.items() if stage.tab == 3}


def _stage(group):
    if type(group) is not int or group not in TRAINING:
        raise ValueError("Unknown world training stage")
    stage = TRAINING[group]
    return f"local gid,tab,name,price={group},{stage.tab},'{stage.name}',{PRICE} "


_CHECK = """
local assist=sp.GetSPGameSystem(UE.USPAdaptiveDifficultySystem.StaticClass())
if not assist or assist:IsOffensiveAssistEnabled()~=false or assist:IsDefenseAssistEnabled()~=false
 then return 'X/assist' end
local balance=modules.PlayerDetailDataModule:GetItemCount(770003)
local info=rep:GetWorldDungeonInfo(gid)
if rep:GetDungeonTabIDByGroupID(gid)~=tab then return 'X/category' end
if not info or info.ID~=gid or info.State~=2 or rep:IsWorldDungeonUnlock(gid)~=true then return 'X/locked' end
"""

_AVAILABLE = _CHECK + """
if info.bPendingAward~=false then return 'X/pending' end
if type(balance)~='number' or balance<0 then return 'X/energy' end
"""

_BEFORE = _AVAILABLE + """
if type(balance)~='number' or balance<price then return 'X/energy' end
"""


def preflight(group):
    return guide._line(_stage(group) + guide._BASE + _BEFORE + """
if page.map or page.levels or page.side then return 'X/page' end
return 'energy|'..balance
""")


# The same F key can also activate a traversal device or a different NPC.
_PROMPT = """
if page.guide then return 'X/guide' end
local inp=modules.InputSystem
local map=inp.SubSystems.InputSystem.ActionNameToLogicKeyByInputStateMap[inp:GetCurrentInputState()]
if not map or not map.CommonInteract or map.CommonInteract~=UE.ELogicKey.LK_Key_F then return 'X/binding' end
local menu=modules.InteractingObjectSubModule.SubSystems.UIActionSystem
local row=menu.ShowDataList[1]
if not row or row.State~=2 or row.NeedRemove or menu.NowSelectedInstanceID~=instance then return 'wait' end
if #menu.ShowDataList~=1 or row.InstanceID~=instance or menu.HandleMap[row.HandleID]~=1
 then return 'X/interaction' end
local action=menu.UIActionTable[instance] and menu.UIActionTable[instance][row.HandleID]
if not action or action.InstanceID~=instance or action.ActionID~=row.HandleID
 or action.ActionName~=row.ActionName or not action.luaobject or not action.callback
 or action.callback~=action.luaobject.ProcessInteractive then return 'X/interaction' end
local prompt=loc(row.ActionName)
"""


def entrance(group, instance, *, after_exit=False):
    # The HUD may briefly retain the previous offer's prompt after settlement.
    # _BEFORE still rejects a real pending reward before reaching this check.
    settling = " if prompt=='领取奖励' then return 'wait' end " if after_exit else ""
    return guide._line(_stage(group) + "local instance=" + guide._id(instance) + " "
                       + guide._WORLD + _BEFORE + _PROMPT + settling + """
if prompt~='开启历练' then return 'X/interaction' end
return 'interact'
""")


_PANEL = """
if not page.levels or page.hud or page.guide or page.side or page.map then return 'wait' end
local p=page.levels
local w=p.widget
local a=controller(modules.DungeonLevelSelectUI,w)
if not a or not a.IsOpenState then return 'wait' end
local s=a.SysRepeatableDungeonsUI
if not s or s.CurDungeonGroupID~=gid or s.IsInDungeonFight~=false or title(w)~=name then return 'X/level' end
if owner and owner~=a.ControllerID then return 'X/changed' end
"""


def highest(group):
    """Only trust the levels belonging to this live selector and its actual unlock flags."""
    return guide._line(_stage(group) + "local owner=nil " + guide._BASE + _AVAILABLE + _PANEL + """
if not s.DungeonListData or #s.DungeonListData==0 then return 'wait' end
local highest=0
for i,t in ipairs(s.DungeonListData) do
 if i>6 or t[2]~=i or t[1]~=gid*10+i then return 'X/level' end
 local unlocked=s:IsDungeonUnLock(t[1])
 if type(unlocked)~='boolean' then return 'wait' end
 if unlocked then highest=i end
end
if highest==0 then return 'X/locked' end
return 'highest|'..a.ControllerID..'|'..highest
""")


_LEVELS = _PANEL + """
local tier=s.DungeonListData[difficulty]
if not tier or tier[2]~=difficulty or tier[1]~=gid*10+difficulty
 or s:IsDungeonUnLock(tier[1])~=true then return 'X/locked' end
local id=tier[1]
local target=name..'·'..tierLabel
local entry
for item,handle in pairs(a.BindTab_LvList) do
 local ev=sp.DelegateEntry.EventIDTable[handle]
 if ev and ev.LuaObject==a and ev.Callback==a.OnClicked_LvListChild and ev.Args[1]==difficulty and ev.Args[2]==id then
  if entry then return 'X/ambiguous' end
  entry=item
 end
end
if not entry or not visible(entry) or not visible(entry.Btn) or not visible(entry.Text_LevelTitle)
 then return 'wait' end
if entry:GetClass():GetName()~='UMG_DungeonLevelSelectUI_EntryBtn_V2_C'
 or tostring(entry.Text_LevelTitle:GetText())~=target then return 'X/level' end
local layer,kind,instance=p.layer,p.kind,p.name
local paths={{'UMG_Dungeon_Right','UMG_BtnChallenge'}}
""" + umg._RESOLVE + """
local selectedTier=a.CurLvWidgetIndex==difficulty and s.CurDungeonId==id and s:GetCurDungeonID()==id
local stamp=table.concat({a.ControllerID,id,balance},'|')
"""

_SELECTED = """
if not selectedTier then return 'choose|'..stamp end
local right=w.UMG_Dungeon_Right
if not state(right.TextTitle,w,false) or tostring(right.TextTitle:GetText())~=target then return 'wait' end
local cost=right.UMG_Common_CurrencyCost.Text_Cost
if not state(cost,w,false) or tostring(cost:GetText())=='' then return 'wait' end
if s:GetCurDungeonContinuousTimes()~=1 or s:GetCurTypeVitalityCost()~=price
 or tostring(cost:GetText())~='消耗：<img id="icon_item_770003"/><S_White20>'..price..'</>'
 then return 'X/cost' end
local expected=hex('进入历练')
local verifiedClearHit=true
""" + umg._BUTTON_LABEL + umg._BOUNDS_ALLOW_EMPTY_POPUP


def levels(group, *, difficulty=1, owner=None, action=None, level=None, copies=1):
    if type(difficulty) is not int or not 1 <= difficulty <= len(TIERS):
        raise ValueError("Invalid training difficulty")
    if type(copies) is not int or copies not in (1, 2):
        raise ValueError("Invalid reward quantity")
    head = (_stage(group) + f"local difficulty,tierLabel={difficulty},'{TIERS[difficulty-1]}' "
            + "local owner=" + ("nil" if owner is None else guide._id(owner)) + " ")
    src = head + guide._BASE + _BEFORE + _LEVELS
    if action is None:
        return guide._line(src + _SELECTED + " return 'ready|'..stamp")
    if owner is None:
        raise ValueError("Missing level page")
    src += " if id~=" + guide._id(level) + " then return 'X/changed' end "
    if action == "choose":
        return guide._line(src + """
if selectedTier then return 'X/changed' end
local button=entry.Btn
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP + " button.OnClicked:Broadcast() return 'picked'")
    if action == "enter":
        return guide._line(src + _SELECTED + f" if balance<price*{copies} then return 'X/energy' end "
                           + "button.OnClicked:Broadcast() return 'entered'")
    raise ValueError("Invalid dungeon action")


def active(level):
    return guide._line("local level=" + guide._id(level) + """
local world=_SP.ModuleManager.CurrentModule.SubModules.WorldDungeonGameplayModule
local current=world and world:GetCurrentActiveGameplaySystem()
if not current then return 'wait' end
if current.SubSystemName~='WorldRepeatableDungeonsGameplaySystem' or current.CurrentDungeonID~=level
 or current.CurrentContinuousFightCount~=1 then return 'X/battle' end
return 'active'
""")


# A first-time combat tip temporarily puts the world into menu state. This
# query deliberately cannot close the combat pause menu or any other dialog.
_GUIDE_TIP = umg._ROOT + umg._EMPTY_POPUP + """
local tip
for _,p in ipairs(panels) do
 if p.kind=='UMG_GuideTips_2K_C' then
  if tip then return 'X/ambiguous' end
  tip=p
 end
end
if not tip then return 'none' end
local modules=_SP.ModuleManager.CurrentModule.SubModules
local active=modules.WorldDungeonGameplayModule:GetCurrentActiveGameplaySystem()
if not active or active.SubSystemName~='WorldRepeatableDungeonsGameplaySystem'
 or active.CurrentDungeonID~=level or active.CurrentContinuousFightCount~=1
 or _SP.WorldStateSystem:GetCurrentWorldState()~=9 or modules.InputSystem:GetCurrentInputState()~=13
 then return 'X/guide' end
local layer,kind,instance=tip.layer,tip.kind,tip.name
if prior and prior~=instance then return 'X/changed' end
""" + umg._RESOLVE + """
local button,blue,visited=nil,false,{}
local count=0
local function walk(x,depth)
 if not x or visited[x] or not x:IsVisible() then return true end
 count=count+1
 if depth>48 or count>500 then return false end
 visited[x]=true
 if x.GetText and tostring(x:GetText())=='蓝光攻击' and state(x,tip.widget,false) then blue=true end
 if x:GetClass():GetName()=='UMG_Common_Btn_Primary_Light_C' then
  local label=x:GetWidgetFromName('Text_Info')
  local btn=x:GetWidgetFromName('Btn_ClickArea')
  if btn and label and tostring(label:GetText())=='确定' and state(label,tip.widget,false)
   and btn:IsA(UE.UButton:StaticClass()) then
   local visible,enabled=state(btn,tip.widget,true,true)
   if visible and enabled then
    if button then return false end
    button=btn
   end
  end
 end
 if x.WidgetTree and not walk(x.WidgetTree.RootWidget,depth+1) then return false end
 if x.GetChildrenCount then
  for i=0,x:GetChildrenCount()-1 do if not walk(x:GetChildAt(i),depth+1) then return false end end
 end
 return true
end
if not walk(tip.widget,0) or not blue or not button then return 'unrecognized' end
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP


def guide_tip(level, *, confirm=None):
    src = "local level=" + guide._id(level)
    if confirm is None:
        return guide._line(src + " local prior=nil " + _GUIDE_TIP + " return 'blue|'..instance")
    return guide._line(src + " local prior='" + umg.identifier(confirm) + "' " + _GUIDE_TIP
                       + " button.OnClicked:Broadcast() return 'confirmed'")


def pending(group, level):
    return guide._line(_stage(group) + "local level=" + guide._id(level) + " " + guide._WORLD + _CHECK + """
if page.guide or info.bPendingAward~=true then return 'wait' end
if info.AwardDungeonID~=level or not info.AwardExpireTime then return 'X/award' end
for _,id in pairs(rep:GetPendingRewardWorldDungeon()) do
 if id==level then return 'award|'..info.AwardExpireTime end
end
return 'wait'
""")


def _award(group, level, expiry):
    return (_stage(group) + "local level,expiry=" + guide._id(level) + "," + guide._id(expiry) + " ")


_PENDING = _CHECK + """
if info.bPendingAward~=true or info.AwardDungeonID~=level or info.AwardExpireTime~=expiry
 then return 'X/award' end
"""


def reward_prompt(group, level, expiry, instance):
    return guide._line(_award(group, level, expiry) + "local instance=" + guide._id(instance) + " "
                       + guide._WORLD + _PENDING + _PROMPT + """
if prompt~='领取奖励' then return 'X/interaction' end
return 'interact'
""")


_POPUP = guide._PANELS + _PENDING + """
local p=page.reward
if not p or page.hud then return 'wait' end
if page.map or page.side or page.guide or page.levels or page.victory then return 'X/page' end
local w=p.widget
local a=controller(modules.DungeonUIModule,w)
if not a then return 'wait' end
local sys=a.System
if sys.SubSystemName~='DungeonRewardConfirm' or sys.DungeonID~=level
 or owner and owner~=a.ControllerID then return 'X/target' end
if type(a.bIsSelMultiple)~='boolean' or a.SingleCost~=price or sys.SingleCost~=price
 or copies==2 and (a.MultiRewardRate~=2 or sys.MultiRewardRate~=2
  or a.MultipleCost~=price*2 or sys.MultiCost~=price*2) then return 'X/cost' end
local layer,kind,instance=p.layer,p.kind,p.name
local paths={{'UMG_Popup_Bottom_Button',decline and 'Btn_2' or 'Btn_1'}}
""" + umg._RESOLVE + """
local slot=copies==2 and w.UMG_Popup_Slot_2 or w.UMG_Popup_Slot_1
local amount=copies*price
local label='消耗<img id="icon_item_770003"/> x'..amount..(copies==2 and '获取2倍奖励' or '获取奖励')
local heading=w.UMG_Popup_Top.TextBlock_Title
if not slot or not state(heading,w,false) or not state(slot.Txt_Magnification,w,false)
 or not state(slot.Txt_Content,w,false) then return 'wait' end
if tostring(heading:GetText())~='领取奖励' or tostring(slot.Txt_Magnification:GetText())~=tostring(copies)
 or tostring(slot.Txt_Content:GetText())~=label then return 'X/label' end
if not decline and balance<amount then return 'X/energy' end
local current=a.bIsSelMultiple and 2 or 1
local stamp=table.concat({a.ControllerID,current,balance,amount},'|')
"""

_CLAIM_BUTTON = """
local verifiedClearHit=true
local expected=hex('领取奖励')
""" + umg._BUTTON_LABEL + umg._BOUNDS_ALLOW_EMPTY_POPUP


def reward(group, level, expiry, copies, *, owner=None, action=None, before=None):
    if type(copies) is not int or copies not in (1, 2):
        raise ValueError("Invalid reward quantity")
    src = (_award(group, level, expiry) + f"local decline=false local copies={copies} local owner="
           + ("nil" if owner is None else guide._id(owner)) + " " + _POPUP)
    if action is None:
        return guide._line(src + _CLAIM_BUTTON + " return 'offer|'..stamp")
    if owner is None:
        raise ValueError("Missing reward dialog")
    if action == "select":
        return guide._line(src + """
local button=slot.Btn_Dungeon
if copies==current or not visible(button) then return 'X/selection' end
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP + " button.OnClicked:Broadcast() return 'picked'")
    if action != "claim":
        raise ValueError("Invalid reward action")
    return guide._line(src + " local before=" + guide._id(before)
                       + " if copies~=current or balance~=before then return 'X/changed' end "
                       + _CLAIM_BUTTON + " button.OnClicked:Broadcast() return 'submitted'")


def decline(group, level, expiry, *, owner=None):
    """Inspect or explicitly decline the current reward. Never use the pay button."""
    src = (_award(group, level, expiry) + "local decline=true local copies=1 local owner="
           + ("nil" if owner is None else guide._id(owner)) + " " + _POPUP + """
local verifiedClearHit=true
local wrap=find(selected.widget,paths[1])
local label=wrap and wrap:GetWidgetFromName('Text_Info')
local caption=label and tostring(label:GetText())
if caption~='放弃奖励' and caption~='不领取' and caption~='放弃领取' then return 'X/decline' end
local expected=hex(caption)
""" + umg._BUTTON_LABEL + umg._BOUNDS_ALLOW_EMPTY_POPUP)
    if owner is None:
        return guide._line(src + " return 'decline|'..a.ControllerID..'|'..balance..'|'..caption")
    return guide._line(src + " button.OnClicked:Broadcast() return 'declined'")


def receipt(group, level, expiry):
    # Reward presentation can replace the whole HUD. Query the authoritative
    # balance and the same dungeon's pending row without dismissing any dialog.
    return guide._line(_award(group, level, expiry) + """
local modules=_SP.ModuleManager.CurrentModule.SubModules
local rep=modules.RepeatableDungeonSystem
local info=rep:GetWorldDungeonInfo(gid)
if not info or info.ID~=gid then return 'wait' end
if info.bPendingAward==true and (info.AwardDungeonID~=level or info.AwardExpireTime~=expiry)
 then return 'X/changed' end
if info.bPendingAward~=false then return 'wait' end
for _,id in pairs(rep:GetPendingRewardWorldDungeon()) do
 if id==level then return 'wait' end
end
return 'balance|'..modules.PlayerDetailDataModule:GetItemCount(770003)
""")


_VICTORY = guide._PANELS + """
local p=page.victory
if not p or page.reward or page.hud then return 'wait' end
if page.map or page.side or page.guide or page.levels then return 'X/page' end
local w=p.widget
local a=controller(modules.GameDungeonSettlementUI,w)
if not a or not a.SysDungeonSettlementData.bExitAllowable then return 'wait' end
local s=a.SysDungeonSettlementData
if s.CurDungeonGroupID~=gid or s.CurDungeonId~=level or loc(a.DungeonsGroupNameId)~=name
 or tostring(w.UMG_BattleResults_Title_Victory.Text_Title:GetText())~='历练成功'
 or owner and owner~=a.ControllerID then return 'X/victory' end
local items={'victory',a.ControllerID}
if not a.DungeonRewardsData or #a.DungeonRewardsData<1 or #a.DungeonRewardsData>64 then return 'wait' end
for _,item in ipairs(a.DungeonRewardsData) do
 items[#items+1]=item.Item_ID..','..item.ItemNum
end
local layer,kind,instance=p.layer,p.kind,p.name
local paths={{'Btn_Exit'}}
""" + umg._RESOLVE + """
local verifiedClearHit=true
local expected=hex('退出历练')
""" + umg._BUTTON_LABEL + umg._BOUNDS_ALLOW_EMPTY_POPUP


def victory(group, level, *, exit_owner=None):
    src = _stage(group) + "local level=" + guide._id(level)
    if exit_owner is None:
        return guide._line(src + " local owner=nil " + _VICTORY + " return finish(items)")
    return guide._line(src + " local owner=" + guide._id(exit_owner) + " " + _VICTORY
                       + " button.OnClicked:Broadcast() return 'exited'")
