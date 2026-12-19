"""Single-frame UMG guards for the activity, difficulty tabs and settlement."""
from .. import umg_query

# The game can switch back to mouse capture while replacing its UI. Keep
# the player controller in cursor mode without touching the desktop pointer.
CURSOR = """
do
 local world=_SP.GetWorld()
 local pc=world and UE.UGameplayStatics.GetPlayerController(world,0)
 if pc and pc.bShowMouseCursor==false then pc.bShowMouseCursor=true end
end
"""
TRANSITIONS = {"start", "resume", "skip", "exit"}

_PAGES = """
local pages={UMG_Balatro_DifficultySelect_Main_V2_C='main',
 UMG_Balatro_DifficultySelect_V2_C='levels',UMG_IntelCenter_CompleteSettlement_V2_C='win',
 UMG_IntelCenter_InterruptSettlement_V2_C='loss'}
local layer,kind,instance,phase
for _,p in ipairs(panels) do
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait/input' end
 if pages[p.kind] then
  if phase then return 'wait/overlap' end
  layer,kind,instance,phase=p.layer,p.kind,p.name,pages[p.kind]
 elseif (p.kind=='UMG_CommonUIController_C' and p.layer=='CanvasPanel_LayerLow')
     or (p.kind=='UMG_BattleDynamicUI_NumberPop_C' and p.layer=='CanvasPanel_LayerInScene') then
 elseif p.kind~='UMG_Common_BottomPlayerInfo_C' and p.kind~='UMG_Common_ToastArea_C'
    and p.kind~='WBP_MainUI_WidgetBlur_C' and p.kind~='UMG_Balatro_OutsideTheGame_V2_C'
    and p.kind~='UMG_BottomPopupPanel_C' then return 'wait/'..p.kind end
end
if not phase then return 'wait/loading' end
"""
_STATE = """
local w=selected.widget
local function label(x,t)
 return x and state(x,w,false) and tostring(x:GetText())==t
end
local mm=_SP.ModuleManager
local stamina=mm:GetSubModule('IntelCenter'):GetCurrentStamina()
if not stamina or not w:GetIsEnabled() or w:GetRenderOpacity()<=0 then return 'wait/window' end
local e=mm:GetSubModule('BalatroEntrance')
local a,level,role,cost,amount,maximum,rid,total,won
local fields={phase,instance,stamina}
if phase=='main' or phase=='levels' then
 local h=mm:GetSubModule('BalatroEntranceUI')
 a=h.ViewModel:GetWidgetLuaObjectByUserWidget(w)
 if not a or a.bIsShow==false or e.bBalatroStartPending or a._characterSwitching
    or a.bOnControllerFadeInAnimationEndCalled==false then return 'wait/transition' end
 if phase=='main' then
  if not label(w.Top.WBP_Common_Title.Txt_System,'红藤秘弈') then return 'wait/main' end
  local entry=a._charList[a._currCharIndex]
  if not entry or not entry.PlayerID then return 'wait/player' end
  role=entry.PlayerID
  local opened,levels={},{}
  for _,id in ipairs(e.UnlockedPlayerIDList) do
   opened[#opened+1]=id
   for _,cfg in ipairs(e:GetLevelsByPlayerID(id)) do
    if e:IsLevelUnlocked(cfg.ID) then levels[#levels+1]=cfg.ID end
   end
  end
  fields={phase,instance,stamina,role,e.bHasUnFinishedRun and 1 or 0,
          table.concat(opened,','),table.concat(levels,','),table.concat(e.PassLevels,',')}
 else
  if not label(w.Top.WBP_Common_Title.Txt_System,'关卡选择')
     or not label(w.Top.WBP_Common_Title.Txt_Title,'红藤秘弈') then return 'wait/title' end
  level=a._SelectedLevelId
  local row=a._DifficultyList[a.selectedIndex+1]
  if not row or row.Config.ID~=level or not label(w.Text_Title,
     tostring(_SP.LocalizeUtil.GetLocalizeText(row.Config.Name))) then return 'wait/selection' end
  local price=w.Reward_Repeat.Text_EnergyCost
  cost=state(price,w,false) and tonumber(tostring(price:GetText()):match('^(%d+)/次$')) or 0
  fields={phase,instance,stamina,level,cost,e.bHasUnFinishedRun and 1 or 0}
 end
else
 local b=mm:GetSubModule('Balatro')
 local g=b and b.DataSystem and b.DataSystem.GameController
 won=phase=='win'
 if not g or not label(w.Text_Title,won and '竞秘成功' or '竞秘失败') then return 'wait/result' end
 rid,total=g:GetCurrentRoundID(),g:GetTotalScore()
 local direct=label(w.Btn_Dark_1.Text_Info,'跳过并退出')
 local skip=direct or label(w.Btn_Dark_1.Text_Info,'跳过')
 local reward=label(w.Btn_Currency_Light.Text_Info,'领取奖励')
 if skip and reward then
  local count=w.CliamReward_Refresh.Text_Count_Complete
  local price=w.CurrencyCost.Text_Cost
  if not state(count,w,false) or not state(price,w,false) then return 'wait/price' end
  local n,mx=tostring(count:GetText()):match('^(%d+)/(%d+)$')
  amount,maximum=tonumber(n),tonumber(mx)
  cost=tonumber(tostring(price:GetText()):match('^消耗：<img id="Icon_Stamina_IntelCenter"/><S_White20>(%d+)</>$'))
  if not amount or not maximum or not cost then return 'wait/price' end
  phase=direct and 'offer_exit' or 'offer'
 elseif not reward and label(w.Btn_Dark_1.Text_Info,'退出') and label(w.Btn_Dark_2.Text_Info,'重新挑战') then
  phase='exit'
 elseif not reward and not skip and label(w.ClosePrompt.Text_Close,'点击空白处继续') then
  phase='summary'
 else return 'wait/settlement' end
 fields={phase,instance,stamina,rid,total,won and 1 or 0,amount or 0,maximum or 0,cost or 0}
end
local stamp=table.concat(fields,'|')
"""
_FRAME = umg_query._ROOT + _PAGES + umg_query._RESOLVE + _STATE
READ = _FRAME + " return stamp"

_ACTION = """
if hex(stamp)~=expected then return 'X/page_changed' end
local button,tab
if phase=='main' and ((action=='open' and not e.bHasUnFinishedRun)
   or (action=='open_saved' and e.bHasUnFinishedRun))
   and label(w.UMG_Balatro_DifficultySelect_Btn.Text_Name,'挑战') then
 button=w.UMG_Balatro_DifficultySelect_Btn.Btn_Click
elseif action=='resume' and phase=='levels' and e.bHasUnFinishedRun and level==arg
   and w.Btn_Resume and label(w.Btn_Resume.Text_Info,'继续游戏') then
 button=w.Btn_Resume.Btn_ClickArea
elseif action=='right' and phase=='main' and not e.bHasUnFinishedRun then
 button=w.UMG_Page_R.Btn_ClickArea
elseif action=='back' and phase=='levels' then
 button=w.Top.WBP_Common_Btn_CloseGroup.Btn_ClickArea
elseif action=='tab' and phase=='levels' and not e.bHasUnFinishedRun then
 for i,row in ipairs(a._DifficultyList) do
  if row.Config.ID==arg and row.IsUnlocked and e:IsLevelUnlocked(arg) then
   local t=_SP.DelegateEntry.EventIDTable[a._TabBtnHandles[i]]
   local x=a._TabListController.BindIndexMap[i]
   if not t or t.LuaObject~=a or t.Callback~=a._OnTabBtnClicked or t.Args[1]~=i or not x
     or x:GetClass():GetName()~='UMG_Balatro_DifficultSelect_Tab_V2_C' or not x:IsVisible()
     or not x:GetIsEnabled() or x:GetRenderOpacity()<=0
     or tostring(x.Text_Tab:GetText())~=tostring(_SP.LocalizeUtil.GetLocalizeText(row.Config.Name))
     then return 'X/tab' end
   button=x.Btn_Click
   tab=true
  end
 end
elseif action=='start' and phase=='levels' and not e.bHasUnFinishedRun and level==arg
   and e:IsLevelUnlocked(level) and label(w.Btn_Start.Text_Info,'开始竞秘') then
 button=w.Btn_Start.Btn_ClickArea
elseif action=='continue' and phase=='summary' then button=w.Btn_Close
elseif action=='skip' and (phase=='offer' or phase=='offer_exit') then button=w.Btn_Dark_1.Btn_ClickArea
elseif action=='exit' and phase=='exit' then button=w.Btn_Dark_1.Btn_ClickArea
elseif action=='reduce' and (phase=='offer' or phase=='offer_exit') and amount>arg and arg>=1 then
 button=w.CliamReward_Refresh.Btn_Reduce.Btn_ClickArea
elseif action=='claim' and (phase=='offer' or phase=='offer_exit') and won and amount==arg and arg>=1 and arg<=maximum
   and cost==arg*5 and stamina>=cost then button=w.Btn_Currency_Light.Btn_ClickArea
else return 'X/action' end
if not button or not button:IsA(UE.UButton:StaticClass()) then return 'X/control' end
if tab then
 if not button:IsVisible() or not button:GetIsEnabled() or button:GetVisibility()~=0 then return 'X/tab_disabled' end
else
 local visible,enabled=state(button,w,true,true)
 if not visible or not enabled then return 'X/disabled' end
end
"""

# The common UI keeps a high empty popup container attached after some transitions.
_BOUNDS = umg_query._BUTTON_BOUNDS_AND_LAYERS.replace(
    "elseif p.kind~='UMG_Common_BottomPlayerInfo_C'", """
  elseif p.kind=='UMG_BottomPopupPanel_C' and p.layer=='CanvasPanel_LayerHigh' then
   local r=p.widget.WidgetTree.RootWidget
   if not r or r:GetName()~='SB_Root' or r:GetChildrenCount()~=1 then return 'X/popup' end
   local ov=r:GetChildAt(0)
   if not ov or ov:GetName()~='Overlay' or ov:GetChildrenCount()~=0 then return 'X/popup' end
  elseif p.kind~='UMG_Common_BottomPlayerInfo_C'""")


def _check(stamp, action, arg):
    if action not in ('open', 'open_saved', 'resume', 'right', 'back', 'tab', 'start',
                      'continue', 'skip', 'exit', 'reduce', 'claim'):
        raise ValueError('Invalid red vine navigation action')
    if type(arg) is not int or not 0 <= arg <= 603:
        raise ValueError('Invalid red vine argument')
    guard = f" local expected,action,arg='{stamp.encode().hex()}','{action}',{arg} "
    return _FRAME + guard + _ACTION + _BOUNDS


def ready(stamp, action, arg=0):
    # Text can be readable while the entrance animation still disables the button.
    checks = _check(stamp, action, arg)
    for reason in ('disabled', 'tab_disabled', 'bounds'):
        checks = checks.replace(f"'X/{reason}'", f"'wait/{reason}'")
    return checks + " return 'ready'"


def click(stamp, action, arg=0):
    # The character pager repeats while pressed. Pair both edges in the same frame.
    send = (" button.OnPressed:Broadcast() button.OnReleased:Broadcast()"
            if action == 'right' else " button.OnClicked:Broadcast()")
    if action in TRANSITIONS:
        send += CURSOR
    return _check(stamp, action, arg) + send + " return 'sent'"
