"""World -> funded purchase -> growth. All game operations are simulated."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import shop_exchange as shop
from plans.silver_city.src.services.growth import coins, service
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot

COIN = shop.COIN


class Arcade:
    def __init__(self, balance=0):
        self.money = balance
        self.games = []

    def balance(self):
        return self.money, 80

    def play(self, game):
        self.games.append(game)
        if game == "coffee":
            return dict(claims=0, stamina_spent=0, reason="locked")
        self.money += 5000
        return dict(claims=1, stamina_spent=5, reason="count_reached")


def test_topup_switches_only_if_needed():
    arcade = Arcade()
    report = coins.top_up(arcade, 6000, 12)
    assert report["gained"] == 10000 and report["stamina_spent"] == 10
    assert arcade.games == ["coffee", "red_vine", "red_vine"]
    assert coins.top_up(arcade, 7000, 100)["rounds"] == []


def test_no_repeated_failed_game_or_overdraw():
    arcade = Arcade()
    assert coins.top_up(arcade, 6000, 30, "coffee")["reason"] == "no_progress"
    assert arcade.games == ["coffee"]
    report = coins.top_up(arcade, 6000, 9, "red_vine")
    assert report["reason"] == "stamina_limit" and report["stamina_spent"] == 5
    assert arcade.games == ["coffee", "red_vine"]


@pytest.mark.parametrize("option", [-1, True, 4.5, "4"])
def test_reject_invalid_limits(option):
    with pytest.raises(ValueError):
        coins.top_up(Arcade(), 100, option)


def test_topup_requires_coin_receipt(monkeypatch):
    arcade = Arcade()
    arcade.play = Mock(return_value=dict(claims=1, stamina_spent=5, reason="count_reached"))
    monkeypatch.setattr(coins, "monotonic", iter([0, 10]).__next__)
    report = coins.top_up(arcade, 1, 30, "red_vine")
    assert report["reason"] == "no_progress" and report["gained"] == 0
    assert arcade.play.call_count == 1


@pytest.mark.parametrize("mode", ["ok", "changed", "preview", "zero"])
def test_shop_requotes_and_checks_stock(monkeypatch, tmp_path, mode):
    arcade = Arcade()
    monkeypatch.setattr(coins, "Arcade", lambda _: arcade)
    ui = Mock()
    initial = shop.Snapshot({COIN: 0, 41030001: 12}, {24: shop.Offer(24, 41030001, 1, 40, 50)})
    funded = replace(initial, inventory={COIN: 5000, 41030001: 12})
    current = initial
    order = shop.plan(funded, {41030001: 1})[0]

    def enter():
        nonlocal current
        if arcade.money:
            current = funded
            if mode == "changed":
                current = replace(funded, offers={24: replace(order.offer, price=60)})

    def confirm(before, product):
        nonlocal current
        assert before == funded and product == order
        current = funded.after(product)

    ui.enter.side_effect = enter
    ui.confirm.side_effect = confirm
    ui.snapshot.side_effect = lambda: current
    result = dict(status="blocked", spent={}, gained={}, remaining={41030001: 1})

    def run():
        shop._exchange(ui, {41030001: 1}, mode=="preview", {COIN: 40}, result, tmp_path/"pending.json",
                       max_stamina=0 if mode=="zero" else 5, coin_source="red_vine")

    if mode == "changed":
        with pytest.raises(ValueError, match="报价"):
            run()
    else:
        run()
    if mode == "ok":
        assert result["gained"] == {41030001: 1} and result["spent"] == {COIN: 40}
        assert result["funding"]["stamina_spent"] == 5
        assert ui.enter.call_count == ui.leave.call_count == 2
    else:
        ui.confirm.assert_not_called()
        if mode in ("preview", "zero"):
            assert arcade.games == []
    assert result["returned_to_world"]


def test_shop_enables_growth_and_replans(monkeypatch, tmp_path):
    role = Role(41, "甲", 3, 0, 0, 3, 4, 1)
    cat = Catalog(1, {11201002: 5000, 11201003: 10000}, {},
                  {(4, i): (5000, 10) for i in range(1, 6)}, (3, 5), (1,),
                  {(1, 0): {1: 20, 41030001: 3}})
    state = Snapshot("test", 1, {41: role}, {1: 50, COIN: 640, 41030001: 2, 11201002: 0, 11201003: 0})
    reader = SimpleNamespace(catalog=cat, snapshot=lambda: state, uid="98", request=Mock(return_value="world"))
    ui = Mock()

    def commit(before, step, op):
        nonlocal state
        assert op == "confirm"
        stock = Counter(before.stock)
        stock.subtract(step.spend)
        state = replace(state, roles={41: step.after}, stock=dict(stock))

    def buy(config, targets, **opts):
        nonlocal state
        item, = targets
        price = {41030001: 40, 11201002: 600}[item]
        assert opts["budget"][COIN] == state.stock[COIN]
        stock = Counter(state.stock)
        stock.update(targets)
        stock[COIN] -= price
        state = replace(state, stock=dict(stock))
        return dict(status="completed", returned_to_world=True, reason="", spent={COIN: price}, gained=targets)

    ui.action.side_effect = commit
    monkeypatch.setattr(service, "CharacterUI", lambda _: ui)
    monkeypatch.setattr(shop, "run_shop_exchange", buy)
    monkeypatch.setattr(service, "_world", lambda _: None)
    report = service.run(reader, "execute", [(41,4)], directory=tmp_path)
    assert report["purchases"] == [] and not ui.action.called
    report = service.run(reader, "execute", [], max_coins=640, directory=tmp_path)
    assert report["reason"] == "complete" and report["coins_spent"] == 640
    assert len(report["purchases"]) == 2 and state.roles[41].level == 4
    assert state.stock[COIN] == 0 and ui.leave.call_count == 2


def test_red_vine_coin_top_up_owns_its_menu_and_never_travels(monkeypatch):
    from plans.silver_city.src.services.red_vine import modes
    from tools.red_vine_native import runtime

    engine = Mock()
    monkeypatch.setattr(runtime, "runtime", engine)
    task = Mock()
    monkeypatch.setattr(modes, "RedVineTask", task)
    game = coins.Arcade(SimpleNamespace(uid="123", target=Mock()))
    game.enter = Mock(return_value="ready")
    game.leave = Mock()
    report = game.play("red_vine")
    engine.assert_called_once()
    game.enter.assert_called_once_with("red_vine")
    task.return_value.run.assert_called_once_with(modes.FARM, 101, 1, 1, auto_retry=False, activity_only=True)
    assert report is task.return_value.run.return_value
    game.leave.assert_called_once_with()


@pytest.fixture
def exit_flow(monkeypatch):
    reader = Mock(uid="123")
    game = coins.Arcade(reader)
    game.screen = game.menu_query("coffee")
    clock = [0.]
    monkeypatch.setattr(coins, "monotonic", lambda: clock[0])
    monkeypatch.setattr(coins, "sleep", lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    return game, reader, clock


def test_coffee_load_does_not_retry_the_close_or_exit(exit_flow):
    game, reader, clock = exit_flow
    reader.request.side_effect = ["ready", "sent", "wait", "ready", "sent", coins.ReadUnavailable(),
                                  *["wait"]*92, "world", "wait", "world", "world"]
    game.leave()
    assert 23 < clock[0] < 60
    writes = [c for c in reader.request.call_args_list if c.kwargs.get("write")]
    assert len(writes) == 2 and not any(c.kwargs.get("transition") for c in writes)
    assert all(("Broadcast" in c.args[0]) == bool(c.kwargs.get("write")) for c in reader.request.call_args_list)
    assert reader.request.call_count == 102
    reader.verify.assert_called_once_with()


def test_coffee_direct_close_and_red_vine_do_not_trigger_a_confirmation(exit_flow):
    game, reader, _ = exit_flow
    reader.request.side_effect = ["ready", "sent", "closed", "world", "world"]
    game.leave()
    assert sum(bool(c.kwargs.get("write")) for c in reader.request.call_args_list) == 1
    reader.reset_mock()
    game.screen = game.menu_query("red_vine")
    reader.request.side_effect = ["ready", "sent", "world"]
    game.leave()
    assert reader.request.call_args_list[1].kwargs == {"write": True, "transition": "world"}


@pytest.mark.parametrize("prefix", [
    ["ready"], ["ready", "sent", "ready"], ["ready", "sent", "ready", "sent"],
])
def test_coffee_unknown_write_or_changed_account_is_never_retried(exit_flow, prefix):
    game, reader, _ = exit_flow
    reader.request.side_effect = [*prefix, ValueError("changed"), "world", "world"]
    with pytest.raises(ValueError, match="changed"):
        game.leave()
    assert reader.request.call_count == len(prefix)+1


def test_coffee_load_timeout_retains_the_only_confirmation(exit_flow):
    game, reader, clock = exit_flow
    reader.request.side_effect = ["ready", "sent", "ready", "sent", *["wait"]*300]
    with pytest.raises(ValueError, match="未确认大世界控制权"):
        game.leave()
    assert 60 <= clock[0] < 61
    assert sum(bool(c.kwargs.get("write")) for c in reader.request.call_args_list) == 2


@pytest.mark.parametrize("write,reply,transient", [
    (False, {"ok": False}, True), (False, {"ok": True, "result": ""}, True),
    (False, {"ok": False, "generation": 8}, False), (False, {"ok": False, "pid": 9}, False),
    (False, {"ok": True, "result": "X/account"}, False), (True, {"ok": False}, False),
])
def test_only_incomplete_reads_are_transient(monkeypatch, write, reply, transient):
    from plans.silver_city.src.services import bridge_io
    from plans.silver_city.src.services.growth.reader import Reader

    status = dict(ok=True, pid=1, generation=2, lua_ready=True, payload={"id": "silver_city"})
    exchange = Mock(side_effect=[status, status, reply] if write else [status, reply])
    monkeypatch.setattr(bridge_io, "exchange", exchange)
    reader = Reader(Mock(binding=SimpleNamespace(pid=1, hwnd=3)))
    with pytest.raises(ValueError) as exc:
        reader.request("return 'dummy'", write=write)
    assert isinstance(exc.value, coins.ReadUnavailable) is transient


_COFFEE_SCENE = """
_SP.NetWork={GetPlayerUID=function()return 123 end}
layer.name='CanvasPanel_LayerDialogue'
layer.z=17
panel.kind='UMG_Popup_Decision_C'
panel.z=513
panel.vis=1
local function label(parent,key,text)
 local v=node(key,parent,'SPTextBlock')
 v.text=text
 v.GetText=function(self)return self.text end
 return v
end
decisionTitle=label(node('UMG_Popup_Top_Decision',panel),'TextBlock_Title','结束经营')
question=label(panel,'TextBlock_Content','是否退出咖啡工坊？')
group.name='UMG_Popup_Bottom_Button'
wrap.name='Btn_1'
lbl.GetText=function()return '退出' end
back=label(node('Btn_2',group),'Text_Info','返回')
low=node('CanvasPanel_LayerDefault',root,'CanvasPanel',14)
bench=node('bench',low,'UMG_CoffeeMake_Main_C',6)
achievement=node('achievement',low,'UMG_CoffeeMake_Achievement_C',261)
selector=node('selector',low,'UMG_IntelligenceCenter_LevelSelect_C',264)
local top=node('UMG_Common_Top',selector)
selector.UMG_Common_Top=top
top.WBP_Common_Title=node('WBP_Common_Title',top)
heading=label(top.WBP_Common_Title,'Txt_System','咖啡工坊')
top.WBP_Common_Title.Txt_System=heading
top.WBP_Common_Btn_CloseGroup=node('WBP_Common_Btn_CloseGroup',top)
local close=node('Btn_ClickArea',top.WBP_Common_Btn_CloseGroup,'SPButton')
top.WBP_Common_Btn_CloseGroup.Btn_ClickArea=close
close.vis=0
closes=0
close.OnClicked={Broadcast=function() closes=closes+1 panel.vis=4 end}
btn.OnClicked={Broadcast=function() clicks=clicks+1 panel.vis=1 low.vis=1 end}
function arrive()
 local world=node('CanvasPanel_LayerDefault',root,'CanvasPanel',14)
 node('HUD',world,'UMG_MainUIController_C')
 loading=node('CanvasPanel_LayerLoading',root,'CanvasPanel',80)
 node('load',loading,'Loading_C')
 UE.EWorldState={EWS_Normal=1,EWS_Fight=3}
 UE.USPCharacterInfoFacade={StaticClass=function()return 1 end}
 UE.USPEnterExitBattleSystem=UE.USPCharacterInfoFacade
 _SP.WorldStateSystem={GetCurrentWorldState=function()return 1 end}
 local role={GetIsInFight=function()return false end,IsInBattleProcess=function()return false end,
  IsRoleTransitioning=function()return false end,GetCurrentCharacterPawnID=function()return true,123 end,
  GetCharacterHealthInfo=function()return true,100 end}
 _SP.GetSPGameSystem=function()return role end
 pc={bShowMouseCursor=false,IsMoveInputIgnored=function()return false end}
 UE.UGameplayStatics.GetPlayerController=function()return pc end
end
"""


def test_coffee_actual_overlay_and_dialog_queries():
    from test_silver_dungeon_navigation import lua_fixture

    lua, run = lua_fixture(_COFFEE_SCENE)
    game = coins.Arcade(Mock(uid="123"))

    def query(script):
        return run(coins.dungeon_query._line(game.account + script))

    assert query(game.menu_query("coffee")) == "ready"
    lua.execute("achievement.z=264")
    assert query(game.menu_query("coffee")).startswith("X/popup")
    lua.execute("achievement.z=261")
    assert query(game.menu_query("coffee", close=True)) == "sent"
    assert query(coins._COFFEE_EXIT) == "ready"
    assert query(coins._COFFEE_WORLD) == "wait"
    for change in ("question.text='是否结束当前的日常营业关卡？'", "back.text='取消'",
                   "decisionTitle.text='放弃奖励'", "heading.text='红藤秘弈'"):
        lua.execute(change)
        assert query(coins._CONFIRM_EXIT) == "X/terms"
        lua.execute("question.text='是否退出咖啡工坊？' back.text='返回' "
                    "decisionTitle.text='结束经营' heading.text='咖啡工坊'")
    assert lua.globals().clicks == 0 and lua.globals().closes == 1
    assert query(coins._CONFIRM_EXIT) == "sent"
    assert query(coins._COFFEE_EXIT) == "closed"
    assert lua.globals().clicks == 1
    lua.execute("main.vis=1")
    assert query(coins._COFFEE_WORLD) == "wait"
    lua.execute("main.vis=4 arrive()")
    assert query(coins._COFFEE_WORLD) == "wait"
    lua.execute("loading.vis=1 pc.bShowMouseCursor=true")
    assert query(coins._COFFEE_WORLD) == "wait"
    lua.execute("pc.bShowMouseCursor=false")
    assert query(coins._COFFEE_WORLD) == "world"
    lua.execute("_SP.NetWork.GetPlayerUID=function()return 456 end")
    assert query(coins._COFFEE_WORLD) == "X/account"
