"""Bounded antique-coin top ups. Only the coffee and Red Vine reward paths are eligible."""
from time import monotonic, sleep

from .....aura_base.src.platform.contracts import TargetRuntimeError
from .. import dungeon_query, pin_unlock_query, umg_query
from .reader import ReadUnavailable, check

SOURCES = {"auto": ("coffee", "red_vine"), "coffee": ("coffee",), "red_vine": ("red_vine",)}
COSTS = {"coffee": 4, "red_vine": 5}
ENTRY = {
    "coffee": (22001, 48, "GinkgoCafe", "UMG_IntelligenceCenter_LevelSelect_C", "咖啡工坊"),
    "red_vine": (21001, 47, "BalatroEntranceUI", "UMG_Balatro_DifficultySelect_Main_V2_C", "红藤秘弈"),
}

_BALANCE = """
local m=_SP.ModuleManager.CurrentModule.SubModules
local balance=m.PlayerDetailDataModule:GetItemCount(21100008)
local stamina=m.IntelCenter:GetCurrentStamina()
return table.concat({balance,stamina},',')
"""

_WORLD = dungeon_query._WORLD + """
if p then return 'X/guide' end
""" + pin_unlock_query._PLAYER

_MENU = umg_query._ROOT + umg_query._EMPTY_POPUP + """
local screen
local selector
if coffee then
 for _,p in ipairs(panels) do
  if p.kind==kind then
   if selector then return 'X/duplicate' end
   selector=p
  end
 end
end
for _,p in ipairs(panels) do
 local k=p.kind
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait'
 elseif k==kind and not screen then screen=p.widget
 elseif coffee and selector and selector.layer=='CanvasPanel_LayerDefault'
  and p.layer==selector.layer and p.z==selector.z and p.rank<selector.rank
  and (k=='UMG_CoffeeMake_Main_C' or k=='UMG_CoffeeMake_Achievement_C') then
 elseif k=='UMG_MainUIController_C' then return 'wait'
 elseif not coffee and k=='UMG_Balatro_OutsideTheGame_V2_C' then
 elseif k=='UMG_BottomPopupPanel_C' and emptyPopup(p) then
 elseif k=='Image' and p.name=='Image_BottomMovieShow' then
 elseif k~='UMG_Common_BottomPlayerInfo_C' and k~='UMG_Common_ToastArea_C'
  and k~='UMG_BattleDynamicUI_NumberPop_C' and k~='UMG_CommonUIController_C'
  and k~='UMG_TouchWidget_C' and k~='WBP_MainUI_WidgetBlur_C' then return 'X/popup/'..k end
end
if not screen or not screen:GetIsEnabled() or screen:GetRenderOpacity()<=0 then return 'wait' end
local top=coffee and screen.UMG_Common_Top or screen.Top
if not top or not top.WBP_Common_Title or tostring(top.WBP_Common_Title.Txt_System:GetText())~=title
 then return 'wait' end
local group=top.WBP_Common_Btn_CloseGroup
local b=group and group.Btn_ClickArea
if not b or not b:IsVisible() or not b:GetIsEnabled() or b:GetVisibility()~=0
 or not b:IsA(UE.UButton:StaticClass()) then return 'wait' end
"""


# After a paid round the PC client can retain the old workbench and
# achievement layer behind the selector, then prompt on exit. This is a
# different decision from abandoning a round or forfeiting settlement.
_COFFEE_DIALOG = umg_query._ROOT + umg_query._WIDGET_HELPERS + """
local selected,menu
for _,p in ipairs(panels) do
 if p.layer=='CanvasPanel_LayerLoading' or p.name=='Image_DisableInput' then return 'wait'
 elseif p.kind=='UMG_Popup_Decision_C' then
  if selected or p.layer~='CanvasPanel_LayerDialogue' then return 'X/dialog' end
  selected=p
 elseif p.kind=='UMG_IntelligenceCenter_LevelSelect_C' then
  if menu then return 'X/duplicate' end
  menu=p
 elseif p.kind:find('Settlement') or p.kind=='UMG_ConfirmAndPauseUI_Main_C' then return 'X/busy' end
end
if not selected then return menu and 'wait' or 'closed' end
if not menu or selected.z<=menu.z then return 'X/menu' end
local title=find(selected.widget,{'UMG_Popup_Top_Decision','TextBlock_Title'})
local body=find(selected.widget,{'TextBlock_Content'})
local back=find(selected.widget,{'UMG_Popup_Bottom_Button','Btn_2','Text_Info'})
local heading=find(menu.widget,{'UMG_Common_Top','WBP_Common_Title','Txt_System'})
if not title or not body or not back or not heading then return 'wait' end
if tostring(heading:GetText())~='咖啡工坊' or tostring(title:GetText())~='结束经营'
 or tostring(body:GetText())~='是否退出咖啡工坊？' or tostring(back:GetText())~='返回'
 then return 'X/terms' end
local paths={{'UMG_Popup_Bottom_Button','Btn_1'}}
local kind=selected.kind
local verifiedClearHit=true
local expected=hex('退出')
""" + umg_query._BUTTON
_COFFEE_EXIT = "local function dialog() " + _COFFEE_DIALOG + """
return 'ready'
end
local result=dialog()
if result=='X/root' then return 'wait' end
return result
"""
_CONFIRM_EXIT = _COFFEE_DIALOG + " button.OnClicked:Broadcast() return 'sent'"

# After leaving the café the world, main widget and pawn can disappear for
# several seconds. A transition may be observed, never advanced with input.
_COFFEE_WORLD = "local function world() " + umg_query._ROOT + """
for _,p in ipairs(panels) do
 if p.layer=='CanvasPanel_LayerLoading' or p.name=='Image_DisableInput'
  or p.name=='Image_BottomMovieShow' or p.kind=='UMG_IntelligenceCenter_LevelSelect_C'
  or p.kind=='UMG_CoffeeMake_Achievement_C' or p.kind=='UMG_CoffeeMake_Main_C'
  or p.kind=='UMG_Popup_Decision_C' then return 'wait' end
end
""" + _WORLD.removeprefix(umg_query._ROOT) + """
return 'world'
end
local result=world()
if result=='X/world' or result=='X/player' or result=='X/root' then return 'wait' end
return result
"""


def validate_funding(limit, source):
    check(type(limit) is int and 0 <= limit < 2**31 and isinstance(source, str) and source in SOURCES,
          "空闲行程预算或古董币来源无效")


class Arcade:
    def __init__(self, reader):
        self.reader = reader
        check(reader.uid.isascii() and reader.uid.isdecimal())
        self.account = f"if tostring(_SP.NetWork:GetPlayerUID())~='{reader.uid}' then return 'X/account' end "

    def balance(self):
        fields = self.reader.request(self.account + _BALANCE).split(",")
        check(len(fields) == 2 and all(x.isascii() and x.isdecimal() for x in fields), "无法核对古董币或空闲行程")
        return tuple(map(int, fields))

    def wait(self, body, expected):
        until = monotonic() + 15
        while True:
            value = self.reader.request(self.account + body)
            if value == expected:
                return
            check(value == "wait" and monotonic() < until, "小游戏界面不符，已停止")
            sleep(.14)

    def enter(self, game):
        jump, kind_id, group, _, _ = ENTRY[game]

        # 14001/14002 are map markers. The two activity jumps below open the menus.
        opening = self.account + _WORLD + f"""
local nav=sp.SystemFunctionController
local jump,t=nav:GetSystemJumpConfig({jump})
if not jump or not t or jump.ID~={jump} or jump.JumpTypeID~={kind_id}
 or t.SystemFunctionGroup~='{group}' then return 'X/jump' end
if not nav:IsSystemJumpValid({jump}) or not nav:IsSystemJumpUnlock({jump})
 or not nav:IsSystemJumpEnable({jump}) then return 'locked' end
if modules.IntelCenter:GetCurrentStamina()<{COSTS[game]} then return 'insufficient_stamina' end
nav:ExecuteSystemJump({jump})
return 'sent'
"""
        result = self.reader.request(opening, write=True, transition="menu")
        if result in ("locked", "insufficient_stamina"):
            return result
        check(result == "sent", "未确认进入小游戏")
        self.screen = self.menu_query(game)
        self.wait(self.screen, "ready")
        return "ready"

    @staticmethod
    def menu_query(game, *, close=False):
        _, _, _, kind, title = ENTRY[game]
        return (f"local kind,title='{kind}','{title}' local coffee={'true' if game == 'coffee' else 'false'} "
                + _MENU + (" b.OnClicked:Broadcast() return 'sent'" if close else " return 'ready'"))

    def finish_coffee_exit(self):
        until = monotonic() + 60
        checking_dialog, stable = True, 0
        while monotonic() < until:
            try:
                value = self.reader.request(self.account + (_COFFEE_EXIT if checking_dialog else _COFFEE_WORLD))
            except ReadUnavailable:
                value = "wait"
            except TargetRuntimeError as exc:
                if exc.code != "growth_unavailable" or exc.detail.get("cause") != "Bridge timed out.":
                    raise
                value = "wait"
            if checking_dialog and value == "ready":
                sent = self.reader.request(self.account + _CONFIRM_EXIT, write=True)
                check(sent == "sent", "未确认咖啡退场提示，未重复提交")
                checking_dialog = False
            elif checking_dialog and value == "closed":
                checking_dialog = False
            elif not checking_dialog and value == "world":
                stable += 1
                if stable >= 2:
                    self.reader.verify()
                    return
            else:
                check(value == "wait", "咖啡退场未就绪")
                stable = 0
            sleep(.25)
        raise ValueError("咖啡退场后未确认大世界控制权，未重复提交")

    def leave(self):
        self.wait(self.screen, "ready")
        coffee = self.screen == self.menu_query("coffee")
        check(coffee or self.screen == self.menu_query("red_vine"), "小游戏入口已变化")
        result = self.reader.request(self.account + self.menu_query("coffee" if coffee else "red_vine", close=True),
                                     write=True, transition=None if coffee else "world")
        check(result == "sent", "未确认退出小游戏")
        sleep(.65)
        if coffee:
            return self.finish_coffee_exit()
        self.wait(_WORLD + "return 'world'", "world")

    def play(self, game):
        if game == "red_vine":
            from tools.red_vine_native.runtime import runtime
            from ..red_vine.modes import RedVineTask, FARM
            runtime()
        else:
            from ..coffee_modes import CoffeeTask
            from ..coffee_workshop import Workshop
        result = self.enter(game)
        if result != "ready":
            return dict(claims=0, stamina_spent=0, reason=result)
        if game == "coffee":
            stats = CoffeeTask(Workshop(self.reader.target)).run("自动刷任务", stage=1, times=1,
                                                               single_cost=COSTS[game])
        else:
            stats = RedVineTask(self.reader.target, lambda _: None).run(
                FARM, 101, 1, 1, auto_retry=False, activity_only=True)
        self.leave()
        return stats


def top_up(arcade, minimum_balance, max_stamina, source="auto"):
    """Recheck after every single game. Never extrapolate a win or a coin drop."""
    validate_funding(max_stamina, source)
    check(type(minimum_balance) is int and minimum_balance > 0, "目标古董币余额无效")
    start, stamina = arcade.balance()
    balance, spent, rounds = start, 0, []
    games = list(SOURCES[source])
    reason = "funded"
    while balance < minimum_balance:
        choices = [g for g in games if COSTS[g] <= min(max_stamina - spent, stamina)]
        if not choices:
            reason = "stamina_limit" if games else "no_progress"
            break
        game = choices[0]
        stats = arcade.play(game)
        claims, cost = stats["claims"], stats["stamina_spent"]
        check(type(claims) is int and claims in (0, 1) and type(cost) is int and cost == claims*COSTS[game],
              "小游戏领取或空闲行程消耗不符")
        previous = balance
        deadline = monotonic() + 3
        while True:
            balance, stamina = arcade.balance()
            if not claims or balance != previous or monotonic() >= deadline:
                break
            sleep(.16)
        check(balance >= previous and (claims or balance == previous), "小游戏古董币变化异常")
        spent += cost
        rounds.append(dict(game=game, reason=stats["reason"], spent=cost, gained=balance - previous))
        if balance == previous:
            games.remove(game)
    return dict(reason=reason, balance=balance, gained=balance-start, stamina_spent=spent, rounds=rounds)
