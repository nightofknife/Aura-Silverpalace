"""Fixed coffee UI operations for the existing game-thread bridge.

Only inspect attached panels. The data tables and controller fields are read-only.
The only order actions are clicks on the visible cards and the Next button.
"""
import re
from dataclasses import dataclass

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from .bridge_io import exchange
from . import umg_query

MENU = "UMG_IntelligenceCenter_LevelSelect_C"
MAIN = "UMG_CoffeeMake_Main_C"
BEANS = "UMG_CoffeeMake_Round_Select_1_C"
EXTRAS = "UMG_CoffeeMake_Round_Select_2_C"
HEAT = "UMG_CoffeeMake_QTE_1_New_C"
FROTH = "UMG_CoffeeMake_QTE_3_New_C"
RESULT = "UMG_IntelCenter_CompleteSettlement_V2_C"
FAILED = "UMG_IntelCenter_InterruptSettlement_V2_C"


@dataclass(frozen=True)
class PeakGoal:
    metric: str = "单量"
    value: int = 100

    def __post_init__(self):
        if self.metric not in ("单量", "分数") or type(self.value) is not int or self.value < 1:
            raise TargetRuntimeError("coffee_limit", "峰值营业需要正整数目标和有效的目标类型。")

    def reached(self, report):
        return report["score" if self.metric == "分数" else "matched"] >= self.value

    def script(self):
        field = "Score" if self.metric == "分数" else "MatchedOrderCount"
        return f"local function reached(data) return data.{field}>={self.value} end "


def request(target, script, *, write=False):
    scope = current_operation_scope()
    if scope is not None:
        scope.checkpoint()
    target.ensure_valid()
    if target.is_foreground() or target.is_minimized():
        raise TargetRuntimeError("coffee_background", "游戏需要失焦且未最小化。")
    line = ("E 750 " + " ".join(script.splitlines()) + "\n").encode()
    reply = exchange(target.binding.pid, line, operation="coffee_ui", kind="coffee",
                     timeout_ms=1100, mutating=write)
    result = reply.get("result")
    if reply.get("ok") is not True or not isinstance(result, str):
        raise TargetRuntimeError("coffee_bridge", "控件请求未确认，停止操作，不重发。")
    if result.startswith("X/"):
        raise TargetRuntimeError("coffee_ui", "咖啡工坊控件状态异常，已停止。", {"reason": result})
    return result


def on_panel(target, view, script, *, write=False):
    if not re.fullmatch(re.escape(view.kind) + r"_[0-9]+", view.name):
        raise TargetRuntimeError("coffee_panel", "面板实例无效。")
    name = umg_query.identifier(view.name)
    kind = umg_query.identifier(view.kind)
    select = f"local kind,instance='{kind}','{name}' "
    return request(target, select + umg_query._ROOT + _GUARD + script, write=write)


_GUARD = """
local panel
for _,p in ipairs(panels) do
 if p.kind==kind then
   if panel or p.name~=instance then return 'X/stale' end
   panel=p.widget
 end
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait' end
 if p.kind:find('Popup') or p.kind:find('Settlement') or p.layer=='CanvasPanel_LayerHigh' then
   return 'X/blocked'
 end
end
if _SP.UIManager.bErrorPanelShow then return 'X/blocked' end
if not panel or panel:GetRenderOpacity()<=0 then return 'wait' end
local function ready(x)
 return x and x:IsVisible() and x:GetIsEnabled() and x:GetRenderOpacity()>0
end
"""

PROCESS = """
local sm=_SP.ModuleManager:GetSubModule('CoffeeMake')
local process=sm:GetCoffeeMakeProcessV2()
local d=process.ProcessData
"""

_CONTROLLER = PROCESS + """
local hud=_SP.ModuleManager:GetSubModule('CoffeeMakeHUD')
local c=hud.ViewModel:GetWidgetLuaObjectByUserWidget(panel)
if not c or not c.bIsShow or not ready(panel) then return 'wait' end
"""

_SELECT = _CONTROLLER + """
if not d or process.bIsPaused then return 'wait' end
if d.GameplayMode~=1 and d.GameplayMode~=2 then return 'X/mode' end
if d.GameplayMode==2 and kind=='UMG_CoffeeMake_Round_Select_1_C' and reached(d) then
 return 'limit'
end
local order=d.ActiveOrderList[1]
if not order or order.RemainingMS<700 then return 'wait' end
if previous~=0 then
 if order.ID==previous or not process.CurrentStepInstance or process.CurrentStepInstance.StepType~=2 then
  return 'wait'
 end
end
if expected~=0 and order.ID~=expected then return 'X/expired' end
local recipe=_SP.DataManager.DataTableMap.C_CoffeeOrder[order.OrderID]
if not recipe or recipe.ID~=order.OrderID or not recipe.IngreID then return 'X/recipe' end
local main=panel.Ingredient_Main
if not ready(main) or c.bConfirmPending or c._NextBtnClicked then return 'wait' end
local list=main.CustomView_ingredient
local n=list:GetListItems()
if not n or n<1 then return 'wait' end
local function card(index)
 if index<0 or index>=n then return end
 local w=list:GetEntryWidgetFromItem(index)
 if not ready(w) or not ready(w.Text_Title) or not w.Panel_Lock or w.Panel_Lock:IsVisible()
   or not w.Btn_Click or not w.Btn_Click:IsVisible() or not w.Btn_Click:GetIsEnabled()
   or not w.Btn_Click:IsA(UE.UButton:StaticClass()) then return end
 return w.Btn_Click
end
local clicks={}
local function add(index)
 local button=card(index)
 if not button then return false end
 clicks[#clicks+1]=button
 return true
end
local bean=recipe.IngreID
local cup=recipe.Cup or 0
local extra=recipe.AddInsList or {}
local first=kind=='UMG_CoffeeMake_Round_Select_1_C'
if first then
 if c.SelectedIngreID~=0 or c.SelectedCupSizeIndex~=0 then return 'X/partial' end
 local idx
 for i,id in ipairs(c.CoffeeIngreIndexMap) do if id==bean then idx=i end end
 if not idx or not add(idx) then return 'wait' end
 if cup>0 and (cup>3 or not add(#c.CoffeeIngreIndexMap+1+cup)) then return 'wait' end
else
 local before=d.StepResultList[1] and d.StepResultList[1].StepResult
 if not before or before.IngreID~=bean or (before.CupInt or 0)~=cup then return 'X/changed' end
 for _,group in pairs(c.SelectedInsIDsByGroup) do
   for _,yes in pairs(group) do if yes then return 'X/partial' end end
 end
 local seen={}
 for _,id in ipairs(extra) do
   local idx
   for i,g in ipairs(c.GroupList) do
     for j,item in ipairs(g.InsList) do
       if item.ID==id then
         if g.bSingle and seen[i] then return 'X/conflict' end
         seen[i]=true
         idx=c.GroupEntryRange[i].StartIndex+j-2
       end
     end
   end
   if not idx or not c.UnlockAddInsIDList[id] or not add(idx) then return 'wait' end
 end
end
local wrap=main.Btn_Next
if not wrap or tostring(wrap.Text_Info:GetText())~='下一步' then return 'X/next' end
for _,button in ipairs(clicks) do button.OnClicked:Broadcast() end
if first then
 if c.SelectedIngreID~=bean or c.SelectedCupSizeIndex~=cup then return 'X/unconfirmed' end
else
 local checked={}
 local count=0
 for _,group in pairs(c.SelectedInsIDsByGroup) do
   for id,yes in pairs(group) do if yes then checked[id]=true count=count+1 end end
 end
 if count~=#extra then return 'X/unconfirmed' end
 for _,id in ipairs(extra) do if not checked[id] then return 'X/unconfirmed' end end
end
if not ready(wrap) or not ready(wrap.Btn_ClickArea)
 or not wrap.Btn_ClickArea:IsA(UE.UButton:StaticClass()) then return 'X/disabled' end
local receipt=table.concat({order.ID,order.OrderID,bean,cup,table.concat(extra,',')},'/')
wrap.Btn_ClickArea.OnClicked:Broadcast()
return receipt
"""


def select(target, view, expected=0, goal=PeakGoal(), *, previous=0):
    if view.kind not in (BEANS, EXTRAS) or type(expected) is not int or expected < 0:
        raise ValueError("Invalid coffee selection")
    if type(previous) is not int or previous < 0 or (previous and view.kind != BEANS):
        raise ValueError("Invalid previous order")
    args = f"local expected,previous={expected},{previous} "
    value = on_panel(target, view, args + goal.script() + _SELECT, write=True)
    if value == "limit":
        return "limit"
    if value == "wait":
        return None
    ticket, order, bean, cup, extras = value.split("/")
    return (int(ticket), int(order), int(bean), int(cup), tuple(map(int, extras.split(","))) if extras else ())


QTE = _CONTROLLER + """
if c.GameStatus~=2 then return 'wait' end
if kind=='UMG_CoffeeMake_QTE_1_New_C' then
 return 'heat'
end
if c.Score>=1 or c.bScoreInterping then return 'wait' end
return table.concat({'froth',c.CursorPositionY,c.PerfectZoneCenter,c.PerfectZoneHalfWidth,c.Score},'/')
"""

SCORE = PROCESS + """
local count=0
for _,o in ipairs(d.CompletedOrderList) do if o.bSuccess then count=count+1 end end
return table.concat({d.StageID,d.Score,#d.CompletedOrderList,count,#d.StarIndexes,
 math.floor(d.ElapsedMS),math.floor(d.ScoreReachTimeMS or -1),d.GameplayMode},'/')
"""


PAUSE = "UMG_ConfirmAndPauseUI_Main_C"
DECISION = "UMG_Popup_Decision_C"

_EXIT = """

if d.GameplayMode~=2 or not process.bIsPaused or not reached(d) or not ready(panel.Text_Title)
 or tostring(panel.Text_Title:GetText())~='暂停中' then return 'X/pause' end
local list=panel.List_Main
if not ready(list) or list:GetListItems()~=2 then return 'wait' end
local button
local resume=false
for i=0,1 do
 local item=list:GetEntryWidgetFromItem(i)
 if not ready(item) or not ready(item.SPTextBlock_Title) then return 'wait' end
 local label=tostring(item.SPTextBlock_Title:GetText())
 if label=='退出经营' then button=item.Button_Click
 elseif label=='继续制作' then resume=true
 else return 'X/pause_label' end
end
if not resume or not button or not button:IsVisible() or not button:GetIsEnabled()
 or not button:IsA(UE.UButton:StaticClass()) then return 'X/pause_button' end
button.OnClicked:Broadcast()
return 'dispatched'
"""

# The current client uses the daily wording even on the peak stage.
_CONFIRM = """
local owner=selected.widget
local title=find(owner,{'UMG_Popup_Top_Decision','TextBlock_Title'})
local content=find(owner,{'TextBlock_Content'})
local pause=false
local coffee=false
for _,p in ipairs(panels) do
 if p.kind=='UMG_ConfirmAndPauseUI_Main_C' then pause=true end
 if p.kind=='UMG_CoffeeMake_Main_C' then coffee=true end
 if p.kind:find('Settlement') then return 'X/settlement' end
end
if not coffee or not pause or not process.bIsPaused or d.GameplayMode~=2 or not reached(d)
 or not state(title,owner,false) or not state(content,owner,false)
 or tostring(title:GetText())~='结束经营' then return 'X/decision' end
local body=tostring(content:GetText())
if body~='是否结束当前的日常营业关卡？' and body~='是否结束当前的峰值营业关卡？' then
 return 'X/decision_text'
end
local verifiedClearHit=true
local expected=hex('确认')
"""


def leave_peak(target, view, goal):
    limit = goal.script()
    if view.kind == PAUSE:
        return on_panel(target, view, limit + PROCESS + _EXIT, write=True)
    if view.kind != DECISION or not re.fullmatch(r"UMG_Popup_Decision_C_[0-9]+", view.name):
        raise ValueError("Unexpected end confirmation")
    args = f"local layer,kind,instance='{umg_query.identifier(view.layer)}','{DECISION}','{view.name}' "
    args += "local paths={{'UMG_Popup_Bottom_Button','Btn_1'}} "
    script = args + umg_query._ROOT + umg_query._RESOLVE + limit + PROCESS + _CONFIRM
    return request(target, script + umg_query._BUTTON + " button.OnClicked:Broadcast() return 'dispatched'", write=True)


_CONTINUE_PEAK = """
local owner=selected.widget
local title=find(owner,{'Text_Title'})
local tip=find(owner,{'ClosePrompt','Text_Close'})
local button=find(owner,{'Btn_Close'})
local reward=find(owner,{'Btn_Currency_Light','Text_Info'})
local resultTitle=kind=='UMG_IntelCenter_CompleteSettlement_V2_C' and '营业完成' or '营业失败'
if d.GameplayMode~=2 or d.Score~=score or d.MatchedOrderCount~=matched
 or not state(title,owner,false) or tostring(title:GetText())~=resultTitle
 or not state(tip,owner,false) or tostring(tip:GetText())~='点击空白处继续'
 or state(reward,owner,false) then return 'X/peak_result' end
local visible,enabled=state(button,owner,true,true)
if not visible or not enabled or not button:IsA(UE.UButton:StaticClass()) then return 'X/close_button' end
"""


def _result_script(view, score, matched):
    if view.kind not in (RESULT, FAILED) or any(type(n) is not int or n < 0 for n in (score, matched)):
        raise ValueError("Invalid coffee settlement")
    args = f"local layer,kind,instance='{umg_query.identifier(view.layer)}','{view.kind}','{umg_query.identifier(view.name)}' "
    args += f"local score,matched={score},{matched} "
    return args + umg_query._ROOT + umg_query._RESOLVE + PROCESS


def continue_peak(target, view, score, matched):
    script = _result_script(view, score, matched) + _CONTINUE_PEAK
    script += umg_query._BUTTON_BOUNDS_AND_LAYERS + " button.OnClicked:Broadcast() return 'dispatched'"
    return request(target, script, write=True)


STAMINA = "return tostring(_SP.ModuleManager:GetSubModule('IntelCenter'):GetCurrentStamina())"
_SWITCH_MODE = """
if not ready(panel.UMG_Common_Top.WBP_Common_Title.Txt_System)
 or tostring(panel.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText())~='咖啡工坊'
 or panel.Switcher_Model:GetActiveWidget()~=previous then return 'X/menu' end
local list=panel.UMG_Tab_Switch.List_Tab
if not ready(list) or list:GetListItems()~=2 then return 'X/tabs' end
local button
for i=0,1 do
 local entry=list:GetEntryWidgetFromItem(i)
 if not ready(entry) or not ready(entry.Txt_Title) then return 'X/tab' end
 if tostring(entry.Txt_Title:GetText())==wanted then
  if button or entry.Img_Select:IsVisible() then return 'X/tab' end
  button=entry.Btn_ClickArea
 end
end
if not button or not button:IsVisible() or not button:GetIsEnabled()
 or not button:IsA(UE.UButton:StaticClass()) then return 'X/tab_button' end
button.OnClicked:Broadcast()
return 'dispatched'
"""
RESTORE_PEAK = "local previous,wanted=panel.BusinessModel,'峰值营业' " + _SWITCH_MODE
RESTORE_DAILY = "local previous,wanted=panel.EndlessMode,'日常营业' " + _SWITCH_MODE

_DAILY = """
local model=panel.BusinessModel
if tostring(panel.UMG_Common_Top.WBP_Common_Title.Txt_System:GetText())~='咖啡工坊'
 or panel.Switcher_Model:GetActiveWidget()~=model then return 'X/menu' end
local list=model.List_Level
if not ready(list) or list:GetListItems()~=7 then return 'X/stages' end
"""

DAILY_STARS = _DAILY + """
local rows={}
for i=0,6 do
 local w=list:GetEntryWidgetFromItem(i)
 if not w or not w:IsVisible() then return 'X/level' end
 if w.Panel_Lock:IsVisible() then rows[i+1]='locked'
 else
  local stars=''
  for j=1,3 do
   local star=w['StarNode'..j]
   if not star or not star:IsVisible() then return 'X/target' end
   local icon=star.Switcher_Collection:GetActiveWidget()
   if not icon then return 'X/target'
   elseif icon==star.Img_Collection then stars=stars..'1'
   elseif icon==star.Img_Normal then stars=stars..'0'
   else return 'X/target' end
  end
  rows[i+1]=stars
 end
end
return table.concat(rows,'/')
"""

_CHOOSE_DAILY = _DAILY + """
local w=list:GetEntryWidgetFromItem(index)
if not ready(w) or w.Panel_Lock:IsVisible() or not ready(w.Text_Name) or
 not w.Btn_Tab:IsVisible() or not w.Btn_Tab:GetIsEnabled() or not w.Btn_Tab:IsA(UE.UButton:StaticClass())
 then return 'X/locked' end
local name=tostring(w.Text_Name:GetText())
if name=='' then return 'X/level' end
if name~=tostring(model.Text_LevelName:GetText()) then w.Btn_Tab.OnClicked:Broadcast() end
return name
"""


def choose_daily(target, view, stage):
    if view.kind != MENU or type(stage) is not int or not 1 <= stage <= 7:
        raise TargetRuntimeError("coffee_stage", "请选择第 1 至 7 关。")
    return on_panel(target, view, f"local index={stage-1} " + _CHOOSE_DAILY, write=True)


_CLAIM = """
local owner=selected.widget
local title=find(owner,{'Text_Title'})
local count=find(owner,{'CliamReward_Refresh','Text_Count_Complete'})
local cost=find(owner,{'CurrencyCost','Text_Cost'})
local balance=_SP.ModuleManager:GetSubModule('IntelCenter'):GetCurrentStamina()
if d.GameplayMode~=mode or d.Score~=score or d.MatchedOrderCount~=matched
 or not state(title,owner,false) or tostring(title:GetText())~='营业完成'
 or not state(cost,owner,false) or balance~=before or balance<price
 or tostring(cost:GetText())~='消耗：<img id="Icon_Stamina_IntelCenter"/><S_White20>'..tostring(price)..'</>'
 then return 'X/reward_cost' end
local amount=mode==2 and tostring(math.floor(price/2)) or '1'
if not state(count,owner,false) or tostring(count:GetText())~=amount..'/'..amount then return 'X/reward_count' end
local paths={{'Btn_Currency_Light'}}
local verifiedClearHit=true
local expected=hex('领取奖励')
"""


def claim_reward(target, view, report, price, before):
    if view.kind != RESULT or not report["passed"]:
        raise TargetRuntimeError("coffee_no_reward", "营业未完成，不能领取。")
    mode = {"peak": 2, "daily": 1}[report["mode"]]
    if (type(price) is not int or price < 1 or price > (100 if mode == 2 else 20)
            or (mode == 2 and price % 2) or type(before) is not int or before < price):
        raise TargetRuntimeError("coffee_cost", "领取消耗超出范围或空闲行程不足，未领取。")
    script = _result_script(view, report["score"], report["matched"])
    script += f" local mode,price,before={mode},{price},{before} " + _CLAIM
    script += umg_query._BUTTON + " button.OnClicked:Broadcast() return 'dispatched'"
    return request(target, script, write=True)
