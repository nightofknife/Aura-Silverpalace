"""Bounded antique-coin top ups. Only the coffee and Red Vine reward paths are eligible."""
from time import monotonic, sleep

from .. import dungeon_query, pin_unlock_query, umg_query
from .reader import check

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
for _,p in ipairs(panels) do
 local k=p.kind
 if p.name=='Image_DisableInput' or p.layer=='CanvasPanel_LayerLoading' then return 'wait'
 elseif k==kind and not screen then screen=p.widget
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
if not closeMenu then return 'ready' end
b.OnClicked:Broadcast()
return 'sent'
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
    def menu_query(game):
        _, _, _, kind, title = ENTRY[game]
        return (f"local kind,title='{kind}','{title}' local coffee={'true' if game == 'coffee' else 'false'} "
                + _MENU)

    def leave(self):
        self.wait(self.screen, "ready")
        result = self.reader.request(self.account + "local closeMenu=true " + self.screen,
                                     write=True, transition="world")
        check(result == "sent", "未确认退出小游戏")
        sleep(.65)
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
