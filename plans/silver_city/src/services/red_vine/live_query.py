"""Single-frame reads and fixed, guarded UMG actions for one red-vine round.

No persistent Lua state. The same snapshot is computed inside every click
request so a delayed decision cannot select cards from a different deal.
"""
from .. import umg_query
from . import navigation_query


_PANEL = """
local pages={UMG_Balatro_Shop_C='shop',UMG_Balatro_OpponentScore_C='opponent',
 UMG_Balatro_Run_C='run',UMG_Balatro_ChallengeVictory_C='victory'}
local app,phase
for _,p in ipairs(panels) do
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading'
    or p.kind=='UMG_Balatro_DifficultySelect_V2_C' or p.kind=='UMG_Balatro_OutsideTheGame_V2_C'
    or p.kind=='UMG_Balatro_HandLevelUp_C' or p.kind=='UMG_Balatro_RoundStart_C'
    or p.kind=='UMG_Balatro_ScoreAnim_C' then return 'wait/mask' end
 if pages[p.kind] then
  if app then return 'wait/overlap' end
  app,phase=p,pages[p.kind]
 elseif (p.kind=='UMG_CommonUIController_C' and p.layer=='CanvasPanel_LayerLow')
     or (p.kind=='UMG_BattleDynamicUI_NumberPop_C' and p.layer=='CanvasPanel_LayerInScene') then
 elseif p.kind=='UMG_BottomPopupPanel_C' and p.layer=='CanvasPanel_LayerHigh' then
  local r=p.widget.WidgetTree.RootWidget
  if not r or r:GetName()~='SB_Root' or r:GetChildrenCount()~=1 then return 'stop/popup' end
  local ov=r:GetChildAt(0)
  if not ov or ov:GetName()~='Overlay' or ov:GetChildrenCount()~=0 then return 'stop/popup' end
 elseif p.kind~='UMG_Common_BottomPlayerInfo_C' and p.kind~='UMG_Common_ToastArea_C'
   and p.kind~='WBP_MainUI_WidgetBlur_C' then return 'stop/'..p.kind end
end
if not app then return 'wait/panel' end
local layer,kind,instance=app.layer,app.kind,app.name
"""

_STATE = """
local b=_SP.ModuleManager:GetSubModule('Balatro')
local g=b and b.DataSystem and b.DataSystem.GameController
local panel=selected.widget
if not g or not panel:GetIsEnabled() or panel:GetRenderOpacity()<=0 then return 'wait/controller' end
if b.bIsShowPauseUI or _SP.UIManager.bErrorPanelShow then return 'stop/paused' end
local a=b.ViewModel:GetWidgetLuaObjectByUserWidget(panel)
local rid=g:GetCurrentRoundID()
local header={phase,instance,rid,g:GetTotalScore(),g:GetMoney()}
local function precise(n)
 if tonumber(tostring(n))==n then return n end
 return string.format('%.17g',n)
end
local mask=''
local function label(x,expected)
 return x and state(x,panel,false) and tostring(x:GetText())==expected
end
if phase=='run' then
 if not a or not a.bIsShow or not a.bShowFinish or not b:GetEnableBalatroUIInput()
    or a._scoreLerpActive or g:GetBlindState()~=1 then return 'wait/animation' end
 if a.isUseTarot or a.hasCardDrag or a.IsPressed or a.IsShowViewHand then return 'stop/manual' end
 local n=#a.CurHandCardList
 if n==0 or #a.HandCardList~=n or #a.ChooseCardList~=n or n~=#g:GetHandCards()
    or n~=math.min(g:GetHandLimit(),n+g:GetDeckCardCount()) then return 'wait/deal' end
 if not label(panel.Btn_Play.Text_Info,'出牌('..g:GetHandsRemaining()..')') then return 'wait/play' end
 if g:GetDiscardsRemaining()>0 and
    not label(panel.Btn_Discard.Text_Info,'弃牌('..g:GetDiscardsRemaining()..')') then return 'wait/discard' end
 local cards,jokers,levels={},{},{}
 for i=1,n do
  local c=a.CurHandCardList[i]
  local v=a.HandCardList[i]
  if a.Order[i]~=i or c.Number~=v.Number or c.Suit~=v.Suit then return 'stop/order' end
  if type(a.ChooseCardList[i])~='boolean' then return 'stop/selection' end
  mask=mask..(a.ChooseCardList[i] and '1' or '0')
  cards[i]=table.concat({c.Number,c.Suit,c.BuffType or 0,c.Edition,c.Seal,c.BuffValue or 0,c.ExtraBonus or 0},',')
 end
 for i,j in ipairs(a.JokerCard.JokerList) do
  jokers[i]=table.concat({j.JokerID,j.Edition,j.Chips,j.Mult,precise(j.MultMultiplier)},',')
 end
 local lv=g:GetHandLevels()
 for i=4,12 do levels[i-3]=lv[i] end
 header[#header+1]=g:GetTargetScore()
 header[#header+1]=g:GetHandsRemaining()
 header[#header+1]=g:GetDiscardsRemaining()
 header[#header+1]=g:GetDeckCardCount()
 header[#header+1]=table.concat(cards,';')
 header[#header+1]=table.concat(jokers,';')
 header[#header+1]=table.concat(levels,',')
elseif phase=='shop' then
 if not a or a.isShowShopAnimation or g:GetBlindState()~=2 or not b:GetEnableBalatroUIInput()
    or not label(panel.Text_Title,'桌边服务')
    or not label(panel.Btn_2.Text_Info,'下一回合') then return 'wait/shop' end
elseif phase=='opponent' or phase=='victory' then
 local title=phase=='opponent' and '回合开始' or '竞秘成功'
 if not label(panel.Text_ChallengeObjective,title) then return 'wait/title' end
 if phase=='victory' and panel.Btn_Nightmare and label(panel.Btn_Nightmare.Text_Info,'红藤尽头')
   and panel.Btn_Settle and label(panel.Btn_Settle.Text_Info,'结算') then
   phase='gateway'
   header[1]=phase
 elseif not panel.ClosePrompt or not label(panel.ClosePrompt.Text_Close,'点击空白处继续') then return 'wait/continue' end
 if phase=='opponent' then
  local goal=tonumber(tostring(panel.Text_Score:GetText()))
  if not goal or goal<=0 then return 'wait/target' end
  header[#header+1]=goal
 end
end
local stamp=table.concat(header,'|')
"""

_FRAME = umg_query._ROOT + _PANEL + umg_query._RESOLVE + _STATE
READ = _FRAME + " return stamp..'|'..mask"

_BUTTON = """
local button
if action=='next' and phase=='shop' then button=panel.Btn_2.Btn_ClickArea
elseif action=='nightmare' and phase=='gateway' then button=panel.Btn_Nightmare.Btn_ClickArea
elseif action=='continue' and (phase=='victory' or phase=='opponent') then button=panel.Btn_Close
elseif action=='play' and phase=='run' then
 if not state(panel.Text_Hand,panel,false) or hex(tostring(panel.Text_Hand:GetText()))~=preview
  or tonumber(tostring(panel.Calculation.Text_Chips:GetText()))~=chips
  or tonumber(tostring(panel.Calculation.Text_Mult:GetText()))~=mult then return 'X/preview' end
 button=panel.Btn_Play.Btn_ClickArea
elseif action=='discard' and phase=='run' and g:GetDiscardsRemaining()>0 then
 button=panel.Btn_Discard.Btn_ClickArea
elseif action=='pick' and phase=='run' then
 local t=a.longPressBtns[index]
 button=t and t._widget
 if not button or button:GetName()~='Btn_Click' or not button:IsVisible() or button:GetVisibility()~=0
    or not button:GetIsEnabled() or not a.BindPokerClicked[index] or a.ChooseCardList[index]
    then return 'X/card_button' end
 local owner=button:GetOuter():GetOuter()
 if owner:GetClass():GetName()~='UMG_Balatro_Hand_C' or not owner:IsVisible()
    or not owner:GetIsEnabled() or owner:GetRenderOpacity()<=0 or owner.Btn_Click~=button
    then return 'X/card_owner' end
else return 'X/action' end
if not button or not button:IsA(UE.UButton:StaticClass()) then return 'X/button' end
if action~='pick' then
 local visible,enabled=state(button,panel,true,true)
 if not visible or not enabled then return 'X/disabled' end
end
"""

_SEND = """
button.OnClicked:Broadcast()
if action=='pick' and not a.ChooseCardList[index] then return 'unknown' end
return 'sent'
"""


def _check(stamp, mask, action, index=0, preview=("", 0, 0)):
    """Only re-encode observed state as hex. No raw game output enters Lua."""
    if action not in ("next", "continue", "pick", "play", "discard", "nightmare"):
        raise ValueError("Unsupported action")
    name, chips, mult = preview
    guard = f"""
    if hex(stamp)~='{stamp.encode().hex()}' or hex(mask)~='{mask.encode().hex()}' then return 'X/changed' end
    local action,index='{action}',{int(index)}
    local preview,chips,mult='{name.encode().hex()}',{int(chips)},{int(mult)}
    """
    return _FRAME + guard + _BUTTON + navigation_query._BOUNDS


def ready(stamp, mask, action, **args):
    checks = _check(stamp, mask, action, **args)
    # A new selection may be acknowledged before its label catches up.
    for reason in ("preview", "disabled", "bounds"):
        checks = checks.replace(f"'X/{reason}'", f"'wait/{reason}'")
    return checks + " return 'ready'"


TRANSITIONS = {"next", "nightmare", "continue"}


def click(stamp, mask, action, index=0, preview=("", 0, 0)):
    send = _SEND
    if action in TRANSITIONS:
        send = send.replace("return 'sent'", navigation_query.CURSOR + " return 'sent'")
    return _check(stamp, mask, action, index, preview) + send


# ScoreData is available while the visible score is still animating. Read
# independently of the current page, before a later hand can replace it.
REPORT = """
local b=_SP.ModuleManager:GetSubModule('Balatro')
local g=b and b.DataSystem and b.DataSystem.GameController
local d=g and g.ScoreData
if not d or not d.totalScore or not d.deltaScore or not d.scoreSteps then return 'wait' end
local rows={d.totalScore,d.deltaScore,d.targetScore,#d.scoreSteps}
local length=0
for _,step in ipairs(d.scoreSteps) do
 local text=tostring(step.label or step.stepType):gsub('|','/')
 length=length+#text+1
 if length>4200 then break end
 rows[#rows+1]=text
end
return table.concat(rows,'|')
"""


def speed(stamp, original):
    if original not in (1, 2):
        raise ValueError("Unknown scale")
    return (_FRAME +
            f" if hex(stamp)~='{stamp.encode().hex()}' or phase~='run' then return 'X/changed' end "
            f" local source={original} " + """
if mask:find('1',1,true) or b.DataSystem.FlowAnimationScale~=source or a.InteractionArea.CurAnimScale~=source then return 'X/scale' end
local button=panel.InteractionArea.UMG_Scale.Btn_Click
local visible,enabled=state(button,panel,true,true)
if not visible or not enabled or not button:IsA(UE.UButton:StaticClass()) then return 'X/disabled' end
""" + navigation_query._BOUNDS + " button.OnClicked:Broadcast() return 'sent'")


SCALE = _FRAME + """
if phase~='run' then return 'X/not_run' end
local speed=b.DataSystem.FlowAnimationScale
if a.InteractionArea.CurAnimScale~=speed then return 'wait/scale' end
return tostring(speed)
"""
