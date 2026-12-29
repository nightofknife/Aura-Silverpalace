"""Fixed, bounded Silver City reward queries. No network or inventory mutations."""
import re

from . import dungeon_query as guide, umg_query as umg

GROUPS = ("daily", "battle_pass", "property_income")

# Always re-read the model on the same game frame as a claim. An empty or
# incomplete model is different from a populated model with nothing pending.
_MODEL = """
local modules=_SP.ModuleManager.CurrentModule.SubModules
local function integer(n) return type(n)=='number' and n>=0 and n<2147483648 and n%1==0 end
local function snapshot()
 local todo,tiers,seen={},{},{}
 if group=='daily' then
  local done,claimed={},{}
  local d=modules.DailyMissions and modules.DailyMissions.SubSystems.DailyMissions
  local info=d and d.DailyMissionInfo
  if not info or not integer(info.SumActivePoint) or not next(info.MissionList or {})
    or not next(d.DailyMissionRewardInfo or {}) then return end
  for _,v in pairs(info.MissionList) do
   if not integer(v.QuestID) or v.QuestID==0 or seen[v.QuestID] or not integer(v.MaxProgress)
     or v.MaxProgress==0 or not integer(v.CurProgress) or type(v.IsGetActivePoint)~='boolean' then return end
   seen[v.QuestID]=true
   if v.IsGetActivePoint then done[#done+1]=v.QuestID end
   if not v.IsGetActivePoint and v.CurProgress>=v.MaxProgress then todo[#todo+1]=v.QuestID end
  end
  seen={}
  for _,v in pairs(d.DailyMissionRewardInfo) do
   local n=v.NeedActivePoint
   if not integer(n) or n==0 or seen[n] or type(v.IsGetReward)~='boolean' then return end
   seen[n]=true
   if v.IsGetReward then claimed[#claimed+1]=n end
   if not v.IsGetReward and info.SumActivePoint>=n then tiers[#tiers+1]=n end
  end
  table.sort(todo) table.sort(tiers) table.sort(done) table.sort(claimed)
  return table.concat({info.SumActivePoint,table.concat(todo,','),table.concat(tiers,','),
   table.concat(done,','),table.concat(claimed,',')},'|')
 elseif group=='battle_pass' then
  local systems=modules.BigMonthCard and modules.BigMonthCard.SubSystems
  local data=systems and systems.Data
  local b=data and data.BigMonthCardInfo
  local period=data and data.BigMonthCardPeriodInfo
  if not b or not period or not integer(period.period_id) or not integer(b.level) or not integer(b.exp)
   or not next(b.events or {}) or not next(b.rewards or {}) then return end
  local done,claimed={},{}
  for _,event in pairs(b.events) do
   local c=event.cfg
   if not c or not integer(c.id) or seen[c.id] or not integer(c.need_count) or c.need_count==0
    or not integer(event.progress) or type(event.claimed)~='boolean' then return end
   seen[c.id]=true
   if event.claimed then done[#done+1]=c.id
   elseif event.progress>=c.need_count then todo[#todo+1]=c.id end
  end
  seen={}
  for _,row in pairs(b.rewards) do
   if not integer(row.level) or not next(row.slots or {}) then return end
   for _,slot in pairs(row.slots) do
    if not integer(slot.reward_grade) or slot.reward_grade>9 or type(slot.claimed)~='boolean'
     or type(slot.unlocked)~='boolean' then return end
    local id=row.level*10+slot.reward_grade
    if seen[id] then return end
    seen[id]=true
    if slot.claimed then claimed[#claimed+1]=id
    elseif slot.unlocked and row.level<=b.level then tiers[#tiers+1]=id end
   end
  end
  table.sort(todo) table.sort(tiers) table.sort(done) table.sort(claimed)
  return table.concat({period.period_id,b.level,b.exp,table.concat(todo,','),table.concat(tiers,','),
    table.concat(done,','),table.concat(claimed,',')},'|')
 else
  local h=modules.House and modules.House.SubSystems.HouseV2
  if not h or type(h.GetTotalCurrentIncome)~='function' then return end
  local ok,n=pcall(h.GetTotalCurrentIncome,h)
  if not ok or type(n)~='number' or not integer(math.floor(n)) then return end
  local intel=modules.IntelCenter and modules.IntelCenter.SubSystems.Collect
  if not intel or not integer(h.LastClaimTime) then return end
  local other=intel:GetTotalPendingIncome()
  if not integer(other) then return end
  local remaining=math.max(0,h.LastClaimTime+300-os.time())
  if remaining>300 then return end
  return table.concat({math.floor(n),other,h.LastClaimTime,remaining},'|')
 end
end
"""


def _model(group):
    if group not in GROUPS:
        raise ValueError("Unknown reward group")
    return "local group='" + group + "' " + _MODEL


def inspect(group):
    cold = """
local systems=modules.BigMonthCard and modules.BigMonthCard.SubSystems
local d=systems and systems.Data
local period=d and d.BigMonthCardPeriodInfo and d.BigMonthCardPeriodInfo.period_id
if integer(period) and period>0 and (d.BigMonthCardInfo==nil
 or type(d.BigMonthCardInfo)=='table' and not next(d.BigMonthCardInfo)) then return 'unloaded' end
""" if group == "battle_pass" else ""
    return guide._line(_model(group) + cold + " return snapshot() or 'X/model'")


# Resolve the current binding instead of assuming a particular letter for BattlePass.
def shortcut(group):
    action = dict(daily="OpenDungeon", battle_pass="BattlePass", property_income="OpenMenu")[group]
    return guide._line(guide._WORLD + """
if p then return 'X/page' end
local inp=modules.InputSystem
local map=inp.SubSystems.InputSystem.ActionNameToLogicKeyByInputStateMap[inp:GetCurrentInputState()]
local key=map and map.""" + action + """
if not key or key<=0 then return 'X/binding' end
""" + {
        "daily": "if key==UE.ELogicKey.LK_Key_F2 then return 'f2' end ",
        "battle_pass": """
for c=65,90 do
 if UE.ELogicKey['LK_Key_'..string.char(c)]==key then return string.char(c+32) end
end
""",
        "property_income": "if key==62 then return 'esc' end ",
    }[group] + "return 'X/binding'")


_PAGE = umg._ROOT + umg._EMPTY_POPUP + umg._WIDGET_HELPERS + """
local allowed={
 UMG_Common_BottomPlayerInfo_C=true,UMG_Common_ToastArea_C=true,UMG_CommonUIController_C=true,
 UMG_TouchWidget_C=true,UMG_BattleDynamicUI_NumberPop_C=true,WBP_MainUI_WidgetBlur_C=true}
local function classify(k)
 if k=='UMG_MainUIController_C' then return 'world' end
 if k=='UMG_DetectiveGuideUI_MainPanel_V2_C' then return 'guide' end
 if k=='UMG_MainMenu_V2_C' then return 'menu' end
 if k=='UMG_Common_ObtainItemsUI_C' then return 'items' end
 if k=='UMG_BigMonthCard_C' then return 'battle_pass' end
 if k=='UMG_RealtySystem_Main_C' then return 'property_income' end
 if k=='UMG_RealtySystem_DetailsScreen_C' then return 'property_detail' end
end
local selected,page,items,settlement,decision
if _SP.UIManager.bErrorPanelShow then return 'X/blocked' end
for _,p in ipairs(panels) do
 local k=p.kind
 local role=classify(k)
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading'
  or k=='UMG_RealtySystem_Tip_C' or k=='UMG_BigMonthCard_Levelup_C'
  or k=='UMG_GeneralTransitions_C' then return 'wait'
 elseif k=='UMG_RealtySystem_Popup_Settlement_V2_C' and not settlement then settlement=p
 elseif k=='UMG_Popup_Decision_C' and not decision then decision=p
 elseif role=='items' and not items then items=p
 elseif role and not selected then selected,page=p,role
 elseif role and (page=='world' or role=='world' or page=='menu' or role=='menu') then return 'wait'
 elseif k=='UMG_BigMonthCard_SecondVX_C' and p.layer=='CanvasPanel_LayerHigh' then
  if p.widget:GetVisibility()~=3 then return 'wait' end
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k=='UMG_ExecutionMark_C' and p.layer=='CanvasPanel_LayerInScene'
  and (p.widget:GetVisibility()==3 or p.widget:GetVisibility()==4) then
 elseif not allowed[k] then return 'X/blocked/'..k end
end
if not selected then return 'wait' end
local w=selected.widget
if decision then
 if page~='property_detail' or items or settlement or decision.z<selected.z
  or (decision.z==selected.z and decision.rank<=selected.rank) then return 'X/popup' end
 page='property_decision'
end
if page=='battle_pass' then
 local t=w.UMG_Common_Top and w.UMG_Common_Top.WBP_Common_Title
 if not t or not t.Txt_Title or not t.Txt_System then return 'wait' end
 if tostring(t.Txt_Title:GetText())~='侦探行令' then return 'wait' end
 local tab=tostring(t.Txt_System:GetText())
 if tab=='纪事' then page='events' elseif tab~='行录' then return 'wait' end
end
if page=='guide' then
 local slot=w.Slot_Main
 if not slot or slot:GetChildrenCount()~=1 then return 'wait' end
 local inner=slot:GetChildAt(0)
 if inner:GetClass():GetName()=='UMG_DetectiveGuide_DailyActive_Main_V2_C' then
  local t=w.UMG_Common_Top and w.UMG_Common_Top.WBP_Common_Title
  if not t or not t.Txt_System or tostring(t.Txt_System:GetText())~='城中漫游' then return 'wait' end
  w,page=inner,'daily'
 end
end
if settlement then
 if page~='property_income' or items or settlement.z<selected.z
  or (settlement.z==selected.z and settlement.rank<=selected.rank) then return 'X/popup' end
 selected,w,page=settlement,settlement.widget,'settlement'
end
if items then
 if page=='world' or page=='menu' or page=='guide'
  or items.z<selected.z or (items.z==selected.z and items.rank<=selected.rank) then return 'X/popup' end
 selected,w,page=items,items.widget,'items'
end
"""
PAGE = guide._line(_PAGE + " return page")


def close(page):
    """Only close the matched page through its own close control."""
    if page not in (*GROUPS, "events", "items", "menu", "guide", "property_detail"):
        raise ValueError("Unknown reward page")
    return guide._line(_PAGE + umg._OBTAIN_EXIT + f" if page~='{page}' then return 'X/page' end " + """
local button
if page=='items' then
 button=obtainExit(w)
else
 local name=page=='menu' and 'UMG_Common_Top_OnlyClose' or 'UMG_Common_Top'
 local top=selected.widget:GetWidgetFromName(name)
 local group=top and top:GetWidgetFromName(page=='menu' and 'UMG_Common_Btn_CloseGroup' or 'WBP_Common_Btn_CloseGroup')
 button=group and group.Btn_ClickArea
end
if not button or not button:IsVisible() or not button:GetIsEnabled() or button:GetVisibility()~=0
 or not button:IsA(UE.UButton:StaticClass()) then return 'X/close' end
button.OnClicked:Broadcast()
return 'sent'
""")
_DAILY_TAB = """
if page~='guide' then return 'X/changed' end
local mod=_SP.ModuleManager.CurrentModule.SubModules.DetectiveGuide
local a=mod and mod.ViewModel and mod.ViewModel:GetWidgetLuaObjectByUserWidget(w)
if not a or a.WidgetBP~=w or not a.bIsShow or not a.bOnControllerFadeInAnimationEndCalled then return 'wait' end
if not a.SystemFunctionTypeList or not a.DetectiveGuideSystem or not a.TabSelectIndex then return 'wait' end
local index
for i,id in ipairs(a.SystemFunctionTypeList) do
 local cfg=a.DetectiveGuideSystem:GetSystemFunctionTypeConfig(id)
 if cfg and cfg.SubModuleName=='DetectiveGuideDailyActivity'
  and tostring(_SP.LocalizeUtil.GetLocalizeText(cfg.TransID))=='城中漫游' then
  if index then return 'X/ambiguous' end
  index=i
 end
end
if not index then return 'X/tab' end
if index==a.TabSelectIndex then return 'wait' end
"""
READY_DAILY = guide._line(_PAGE + " if page=='daily' then return 'daily' end " + _DAILY_TAB + " return 'ready'")
OPEN_DAILY = guide._line(_PAGE + _DAILY_TAB + """
a:JumpToTabUseIndex(index)
return 'sent'
""")

# The claim label and button must belong to the same single-action widget.
# UniFallView virtualizes its rows, so visit only currently realized entries.
_FIND = """
local labels={
 menu={['地产']=true},
 mission={['领取']=true},tier={[tostring(threshold)]=true}}
local function visible(x)
 return x and x:IsVisible() and x:GetRenderOpacity()>0 and x:GetIsEnabled()
end
local seen,candidates={},{}
local count=0
local function visit(x,depth)
 if not visible(x) or seen[x] then return 0 end
 seen[x]=true
 count=count+1
 if depth>64 or count>1800 then error('reward tree overflow') end
 local kind=x:GetClass():GetName()
 local n,b,hit,bad=0,nil,false,false
 if x.GetText and kind:find('TextBlock') then
  local text=tostring(x:GetText())
  hit=labels[action][text]==true
  local progress=action=='mission' and x:GetName()=='Text_Title'
   and (text=='累计消耗10点空闲行程' or text=='累计消耗150点精力')
  bad=text:find('购买') or text:find('解锁') or text:find('自选') or (not progress and text:find('消耗'))
    or text:find('升级') or text:find('前往') or text:find('情报')
 end
 if x:IsA(UE.UButton:StaticClass()) and x:GetVisibility()==0 then n,b=1,x end
 local function add(z)
  local m,y,h,d=visit(z,depth+1)
  n=n+m b=b or y hit=hit or h bad=bad or d
 end
 if x.WidgetTree then add(x.WidgetTree.RootWidget) end
 if x.GetChildrenCount then
  for i=0,x:GetChildrenCount()-1 do
   local child=x:GetChildAt(i)
   if kind~='WidgetSwitcher' or x:GetActiveWidget()==child then add(child) end
  end
 end
 if x.GetEntryWidgetFromItem and x.GetListItems then
  local size=x:GetListItems()
  if type(size)=='number' and size>=0 and size<=128 then
   for i=0,size-1 do add(x:GetEntryWidgetFromItem(i)) end
  end
 end
 if n==1 and hit and x.WidgetTree and x~=w then
  local id=(kind..'_'..x:GetName()..'_'..b:GetName()):lower()
  if bad or id:find('buy') or id:find('purchase') or id:find('unlock') or id:find('upgrade')
    or id:find('intel') or id:find('selectgift') then
   candidates[b]=false
  elseif candidates[b]==nil and (action~='tier' or id:find('reward') or id:find('award')) then
   candidates[b]=true
  end
 end
 return n,b,hit,bad
end
visit(w,0)
local button
local top
for candidate,eligible in pairs(candidates) do
 local x,y,bw,bh=rect(candidate)
 if eligible and bw>0 and bh>0 and x>=0 and y>=0 then
  if button and (action~='mission' or top==y) then return 'X/ambiguous' end
  if not top or y<top then button,top=candidate,y end
 end
end
if not button then return 'wait' end
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP


_PASS_BOUNDS = umg._BOUNDS_ALLOW_EMPTY_POPUP.replace(
    "elseif p.kind=='UMG_BottomPopupPanel_C' then",
    """elseif p.kind=='UMG_BigMonthCard_SecondVX_C' and p.layer=='CanvasPanel_LayerHigh'
       and p.widget:GetVisibility()==3 then
       elseif p.kind=='UMG_BottomPopupPanel_C' then""")


def _event(click):
    return " button.OnClicked:Broadcast() return 'sent'" if click else " return 'ready'"


def realty_button(src, *, click):
    """Same button and layer checks for income, assignments and purchases."""
    return guide._line(src + """
if not button or not button:IsVisible() or not button:GetIsEnabled() or button:GetVisibility()~=0
 or not button:IsA(UE.UButton:StaticClass()) then return 'wait' end
""" + umg._BOUNDS_ALLOW_EMPTY_POPUP + _event(click))


def pass_tab(events, *, click=True):
    source, index = ("battle_pass", 1) if events else ("events", 0)
    return guide._line(_PAGE + f" if page~='{source}' then return 'X/tab' end local index={index} " + """
local list=w.Tab_PC.List_Tab
if not list or list:GetListItems()~=3 then return 'X/list' end
local row=list:GetEntryWidgetFromItem(index)
local button=row and row.Btn_ClickArea
if not button or not row:IsVisible() or not button:IsVisible() or not button:GetIsEnabled()
 or not button:IsA(UE.UButton:StaticClass()) then return 'X/tab' end
""" + _PASS_BOUNDS + _event(click))


def button(action, expected, threshold=0, *, click=False):
    group = {"tier": "daily", "mission": "daily", "battle_pass": "battle_pass",
             "events": "battle_pass", "property_income": "property_income", "menu": "property_income"}[action]
    page = action if action in ("menu", "events") else group
    if type(threshold) is not int or not 0 <= threshold < 2**31:
        raise ValueError("Invalid reward tier")
    if not re.fullmatch(r"[0-9,|]{1,2048}", expected):
        raise ValueError("Invalid reward snapshot")
    src = (_PAGE + f" if page~='{page}' then return 'X/page' end " + _model(group)
           + f" local action,threshold='{action}',{threshold} local current=snapshot() ")
    if group == "property_income":
        # Income can accrue during navigation. A drop can indicate another claim.
        amount, _, last, remaining = map(int, expected.split("|"))
        if action != "menu" and (amount <= 0 or remaining):
            raise ValueError("No pending income")
        src += f" local minAmount,previous={amount},{last} " + """
local amount,other,last,cooldown=(current or ''):match('^(%d+)|(%d+)|(%d+)|(%d+)$')
if action~='menu' and cooldown~='0' then return 'X/changed' end
if not amount or tonumber(amount)<minAmount or tonumber(last)~=previous then return 'X/changed' end
"""
    else:
        src += f" if current~='{expected}' then return 'X/changed' end "
    if action == "mission":
        src += " if not current:match('^%d+|%d') then return 'X/mission' end "
    if action == "property_income":
        return realty_button(src + """
local c=modules.RealtySystem.ViewModel:GetWidgetLuaObjectByUserWidget(w)
local wrap=w.UMG_RS_CumulativeEarnings
if not c or c.WidgetBP~=w or not c.bIsShow or not c.bOnControllerFadeInAnimationEndCalled
 or not wrap or c.CumulativeEarnings~=wrap or not wrap:IsVisible() then return 'wait' end
if tostring(w.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText())~='城市地产' then return 'X/title' end
local label=tostring(wrap.Text_State:GetText())
if label:match('^%d+:%d+后可领取收益$') then return 'cooldown' end
if label~='当前可领取' then return 'X/label' end
local display=tostring(wrap.Text_CumulativeEarnings:GetText()):gsub(',','')
if tonumber(display)~=c.TotalIncome or math.abs(c.TotalIncome-tonumber(amount))>10 then return 'wait' end
local button=wrap.Btn_Claim
""", click=click)
    if group == "battle_pass":
        src += """
local events,slots=current:match('^%d+|%d+|%d+|([^|]*)|([^|]*)|')
if not events or (action=='events' and events=='' or action=='battle_pass' and slots=='') then return 'X/claimed' end
local wrap=w.Btn_Reward
local button=wrap and wrap.Btn_ClickArea
if not button or not wrap:IsVisible() or not wrap:GetIsEnabled() or not button:IsVisible()
 or not button:GetIsEnabled() or not button:IsA(UE.UButton:StaticClass()) then return 'wait' end
if wrap:GetName()~='Btn_Reward' or button:GetName()~='Btn_ClickArea' or not wrap.Text_Info:IsVisible()
 or tostring(wrap.Text_Info:GetText())~='一键收取' then return 'X/label' end
"""
        return guide._line(src + _PASS_BOUNDS + _event(click))
    if action == "tier":
        src += """
local tiers=current:match('^%d+|[^|]*|([^|]*)|')
if not (','..tiers..','):find(','..threshold..',',1,true) then return 'X/tier' end
"""
    return guide._line(src + _FIND + _event(click))
