"""Fixed game UI operations compiled into the PC host. Never sent by the task."""
from . import coffee_controls as cc, umg_query as umg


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
if previous~=0 then
 for _,p in ipairs(panels) do
  if p.kind:find('UMG_CoffeeMake_QTE_') then
   local old=hud.ViewModel:GetWidgetLuaObjectByUserWidget(p.widget)
   if not old or old.bIsShow~=false then return 'wait' end
  end
 end
end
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
 if c.SelectedIngreID~=0 or c.SelectedCupSizeIndex~=0 then
  if previous~=0 then return 'wait' end
  return 'X/partial'
 end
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
if not wrap:IsVisible() or wrap:GetRenderOpacity()<=0 or not wrap.Btn_ClickArea:IsVisible() then return 'wait' end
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


SCORE = PROCESS + """
local count=0
for _,o in ipairs(d.CompletedOrderList) do if o.bSuccess then count=count+1 end end
return table.concat({d.StageID,d.Score,#d.CompletedOrderList,count,#d.StarIndexes,
 math.floor(d.ElapsedMS),math.floor(d.ScoreReachTimeMS or -1),d.GameplayMode},'/')
"""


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


_CLAIM = """
local owner=selected.widget
local title=find(owner,{'Text_Title'})
local count=find(owner,{'CliamReward_Refresh','Text_Count_Complete'})
local cost=find(owner,{'CurrencyCost','Text_Cost'})
local balance=_SP.ModuleManager:GetSubModule('IntelCenter'):GetCurrentStamina()
if d.StageID~=stageId or d.GameplayMode~=mode or d.Score~=score or d.MatchedOrderCount~=matched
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

# Only ignore an empty, known placeholder. Keep all actual modal children.
_ROOT = umg._ROOT + umg._EMPTY_POPUP + """
for i=#panels,1,-1 do
 local p=panels[i]
 if p.kind=='UMG_BottomPopupPanel_C' and emptyPopup(p) then table.remove(panels,i) end
end
"""
_OWNER = """
local selected
for _,p in ipairs(panels) do
 if p.kind==kind then
  if selected or p.name~=instance then return 'X/stale' end
  selected=p
 end
end
if not selected then return 'X/stale' end
"""
_GOAL = """
local function reached(data)
 return (@metric@==1 and data.Score or data.MatchedOrderCount)>=@goal@
end
"""
_CLICK = " button.OnClicked:Broadcast() return 'dispatched' "
_TITLE = """
local title=find(selected.widget,{'UMG_Common_Top','WBP_Common_Title','Txt_System'})
if not state(title,selected.widget,false) or tostring(title:GetText())~='咖啡工坊' then return 'X/menu' end
"""
_RESULT = """
local title=find(selected.widget,{'Text_Title'})
local caption=kind=='UMG_IntelCenter_CompleteSettlement_V2_C' and '营业完成' or '营业失败'
if not state(title,selected.widget,false) or tostring(title:GetText())~=caption then return 'X/result' end
"""
_HEAT = _CONTROLLER + umg._WIDGET_HELPERS + """
if c.GameStatus~=2 then return 'wait' end
local cursor=panel:GetWidgetFromName('Image_Cursor')
local goal=panel:GetWidgetFromName('Image_Bar_QTE_1')
if not state(cursor,panel,false) or not state(goal,panel,false) then return 'wait' end
local _,y,_,h=rect(cursor)
local _,target,_,size=rect(goal)
if h<=0 or size<=0 then return 'wait' end
if y+h/2<=target+size/2+size*.7 then return 'release' end
return 'hold'
"""
_GAUGE = _CONTROLLER + """
local points={}
for _,key in ipairs({'Image_Cursor','Image_Bar_QTE_1'}) do
 local x=panel:GetWidgetFromName(key)
 points[#points+1]=tostring(x and x:IsVisible())
end
return table.concat({tostring(c.GameStatus),tostring(process.bIsPaused),points[1],points[2]},'/')
"""
_FROTH = _CONTROLLER + """
if c.GameStatus~=2 or c.Score>=1 or c.bScoreInterping then return 'wait' end
if c.Score<0 or c.PerfectZoneHalfWidth<=0 then return 'X/froth' end
if math.abs(c.CursorPositionY-c.PerfectZoneCenter)>c.PerfectZoneHalfWidth*.65 then return 'wait' end
return 'tap'
"""
_PAUSE = PROCESS + _GOAL + """
if d.GameplayMode~=2 or process.bIsPaused or not reached(d) or not process.CurrentStepInstance
 or process.CurrentStepInstance.StepType~=2 then return 'X/pause' end
return 'tap'
"""
_CURSOR = """
local p=UE.UGameplayStatics.GetPlayerController(_SP.GetWorld(),0)
if not p then return 'loading' end
if p.bShowMouseCursor==false then p.bShowMouseCursor=true end
return tostring(p.bShowMouseCursor)
"""


def _member(kind):
    return f" local kind='{kind}' local instance=kind..'_@owner@' " + _OWNER


def _paths(paths):
    return " local paths={" + ",".join(umg.path_literal(p, True) for p in paths) + "} "


def catalog():
    """Compile a finite list of host commands. The only placeholders are integers."""
    operations = {}

    def register(op, source, *, write=False, paid=False, internal=False):
        if op in operations:
            raise ValueError(op)
        text = " ".join(source.splitlines())
        if len(text.encode("utf8")) > 32000 or (not write and "Broadcast(" in text):
            raise ValueError("Invalid coffee operation " + op)
        operations[op] = dict(source=text, write=write, paid=paid, internal=internal)

    def guarded(kind):
        return _ROOT + _member(kind) + _GUARD

    def resolved(kind):
        return _ROOT + _member(kind) + umg._WIDGET_HELPERS

    register("panels", _ROOT + umg._LIST)
    register("balance", STAMINA)
    register("score", SCORE)
    register("cursor", _CURSOR, write=True, internal=True)
    register("targets", guarded(cc.MENU) + DAILY_STARS)
    register("choose_daily", guarded(cc.MENU) + "local index=@stage@-1 " + _CHOOSE_DAILY, write=True)
    register("to_daily", guarded(cc.MENU) + RESTORE_DAILY, write=True)
    register("to_peak", guarded(cc.MENU) + RESTORE_PEAK, write=True)
    for name, (kind, paths) in cc.FIELDS.items():
        register(name, resolved(kind) + _paths(paths) + umg._READ)
    for op, (kind, path, caption) in cc.BUTTONS.items():
        source = resolved(kind) + (_TITLE if kind == cc.MENU else _RESULT) + _paths((path,))
        source += f"local expected='{caption.encode().hex()}' local verifiedClearHit=false " + umg._BUTTON
        if kind == cc.MENU:
            register("check_" + op, source + " return 'ready'")
        register(op, source + _CLICK, write=True)

    register("beans", guarded(cc.BEANS) + _GOAL + "local expected,previous=0,@previous@ " + _SELECT, write=True)
    register("extras", guarded(cc.EXTRAS) + "local expected,previous=@expected@,0 " + _SELECT, write=True)
    register("gauge", guarded(cc.HEAT) + _GAUGE)
    register("heat", guarded(cc.HEAT) + _HEAT, write=True)
    register("froth", guarded(cc.FROTH) + _FROTH, write=True)
    register("pause_peak", guarded(cc.BEANS) + _PAUSE, write=True)
    register("exit_peak", guarded(cc.PAUSE) + _GOAL + PROCESS + _EXIT, write=True)
    register("confirm_peak", resolved(cc.DECISION) + _paths(("UMG_Popup_Bottom_Button.Btn_1",)) +
             _GOAL + PROCESS + _CONFIRM + umg._BUTTON + _CLICK, write=True)
    for name, kind in (("continue_peak", cc.RESULT), ("continue_failed", cc.FAILED)):
        register(name, resolved(kind) + "local score,matched=@score@,@matched@ " + PROCESS +
                 _CONTINUE_PEAK + umg._BUTTON_BOUNDS_AND_LAYERS + _CLICK, write=True)
    for name, mode in (("claim_daily", 1), ("claim_peak", 2)):
        args = f"local mode,stageId,price,before,score,matched={mode},@stage_id@,@price@,@before@,@score@,@matched@ "
        register(name, resolved(cc.RESULT) + args + PROCESS + _CLAIM + umg._BUTTON + _CLICK, write=True, paid=True)
    return operations
