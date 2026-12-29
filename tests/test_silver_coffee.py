"""Coffee task regression without a game, desktop capture, or TCP endpoint."""
from contextlib import nullcontext
from unittest.mock import Mock, call

from silver_coffee_support import simulated_ui

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import coffee_workshop as coffee, coffee_controls as cc
from plans.silver_city.src.services.umg import Panel, Widget


def view(kind):
    return Panel("CanvasPanel_LayerDefault", kind, kind + "_123", 14, 1)


def widget(text=None, *, y=0, visible=True):
    return Widget("Image", visible, True, (0, y-5, 20, 10), text)


@pytest.fixture
def run(monkeypatch):
    target = Mock()
    target.binding.pid = 123
    target.operation.side_effect = nullcontext
    target.is_foreground.return_value = False
    target.is_minimized.return_value = False
    ui = Mock()
    ui.send.return_value = "dispatched"
    monkeypatch.setattr(coffee, "CoffeeUI", lambda _: ui)
    clock = [0.]

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(coffee, "sleep", sleep)
    monkeypatch.setattr(coffee, "monotonic", lambda: clock[0])
    return coffee.Workshop(target)


def test_return_waits_for_free_world_control(run):
    hud = view("UMG_MainUIController_C")
    run.ui.panels.side_effect = [[view(cc.MENU)], [], [hud], [hud], [hud]]
    scene = dict(map="SP_OW_Main", world_state=1, paused=False)
    player = dict(player_controlled=True, cursor_visible=False, move_input_ignored=False)
    run.ui.host.read.side_effect = [
        (dict(sample_age_ms=10), [scene, dict(player, move_input_ignored=True)]),
        (dict(sample_age_ms=10), [scene, player]),
        (dict(sample_age_ms=10), [scene, player]),
    ]
    run.return_to_world()
    run.ui.close_menu.assert_called_once_with()
    assert run.ui.host.read.call_count == 3


def test_leave_dialog_and_map_load_only_once(run):
    hud, menu, prompt = map(view, ("UMG_MainUIController_C", cc.MENU, cc.DECISION))
    run.ui.close_menu.return_value = menu
    run.ui.panels.side_effect = [
        [menu, prompt], [menu, prompt], TargetRuntimeError("umg_root", "loading"),
        *[[]]*91, [hud], [hud], [hud], [hud], [hud],
    ]
    good = (dict(sample_age_ms=10), [dict(map="SP_OW_Main", world_state=1, paused=False),
                                    dict(player_controlled=True, cursor_visible=False, move_input_ignored=False)])
    run.ui.host.read.side_effect = [
        TargetRuntimeError("public_host_rejected", "new scene", {"operation": "data.batch", "reason": "SCENE_CHANGED"}),
        good, TargetRuntimeError("public_sample_incomplete", "loading"), good, good,
    ]
    run.return_to_world()
    run.ui.confirm_exit.assert_called_once_with(menu, prompt)
    run.ui.close_menu.assert_called_once_with()
    run.ui.exit_scene.assert_called_once_with()
    assert run.ui.host.read.call_count == 5


def test_never_retry_stale_or_unknown_exit_click(run):
    menu, prompt = map(view, (cc.MENU, cc.DECISION))
    run.ui.close_menu.return_value = menu
    run.ui.panels.return_value = [menu, prompt]
    run.ui.confirm_exit.side_effect = TargetRuntimeError("public_host_rejected", "changed",
                                                       {"operation": "ui.activate", "reason": "SCENE_CHANGED"})
    with pytest.raises(TargetRuntimeError):
        run.return_to_world()
    run.ui.close_menu.assert_called_once_with()
    run.ui.confirm_exit.assert_called_once_with(menu, prompt)
    run.ui.exit_scene.assert_not_called()


@pytest.mark.parametrize("kind", [cc.MENU, cc.DECISION])
def test_return_does_not_repeat_close_on_timeout_or_popup(run, kind):
    run.ui.panels.return_value = [view(kind)]
    with pytest.raises(TargetRuntimeError) as exc:
        run.return_to_world()
    assert exc.value.code == "coffee_return"
    run.ui.close_menu.assert_called_once_with()


def test_two_steps_once_and_read_only_result(monkeypatch, run):
    run.settle = Mock(side_effect=lambda view, report, settlement, cost: report)
    hud, beans, extras, result = map(view, (cc.MAIN, cc.BEANS, cc.EXTRAS, cc.RESULT))
    run.ui.panels.side_effect = [[hud, beans], [hud, beans], [hud, beans], [hud, beans, extras],
                                 [hud, extras], [hud, extras], [hud, result], [hud, result]]
    run.ui.read.return_value = [widget(), widget(), widget()]
    select = Mock(return_value=(3, 77, 44, 2, (19,)))
    monkeypatch.setattr(cc, "select", select)
    run.ui.send.return_value = "7/500/2/2/3/8000/5400/1"
    report = run.run()
    run.settle.assert_called_once_with(result, report, "退出", None)
    assert report["submitted"] == 1 and report["matched"] == 2 and report["stars"] == 3
    assert report["score"] == 500 and report["passed"]
    assert select.call_args_list == [call(run.ui, beans, 0, cc.PeakGoal()), call(run.ui, extras, 3, cc.PeakGoal())]
    run.ui.click.assert_not_called()
    run.ui._request.assert_not_called()
    assert not any(c.args[0] in ("heat","froth","pause_peak") for c in run.ui.send.call_args_list)


@pytest.mark.parametrize("kind", [cc.RESULT, cc.FAILED])
def test_existing_settlement_only_read(monkeypatch, run, kind):
    run.ui.panels.return_value = [view(cc.MAIN), view(kind)]
    run.ui.read.return_value = [widget(visible=False)] * 3
    read = Mock(return_value="7/0/1/0/0/100000/-1/1")
    run.ui.send = read
    result = run.run(start=True)
    assert result["submitted"] == 0 and result["passed"] == (kind == cc.RESULT)
    read.assert_called_once_with("score")
    run.ui._request.assert_not_called()
    assert not any(c.args[0] in ("heat","froth","pause_peak") for c in run.ui.send.call_args_list)


def test_inconsistent_stars_not_reported(monkeypatch, run):
    run.ui.panels.return_value = [view(cc.MAIN), view(cc.RESULT)]
    run.ui.read.return_value = [widget(), widget(), None]
    run.ui.send.return_value = "7/1200/5/5/3/12345/8000/1"
    with pytest.raises(TargetRuntimeError) as err:
        run.run()
    assert err.value.code == "coffee_stars"


@pytest.mark.parametrize("foreground,minimized", [(True, False), (False, False), (False, True)])
def test_coffee_uses_bound_window_without_a_rendered_viewport(run, foreground, minimized):
    run.target.is_foreground.return_value = foreground
    run.target.is_minimized.return_value = minimized
    run.check_window()
    run.target.ensure_available.assert_called()
    run.target.focus.assert_not_called()


def test_lost_window_stops_before_panels(run):
    run.target.ensure_available.side_effect = TargetRuntimeError("window_target_lost", "lost")
    with pytest.raises(TargetRuntimeError):
        run.run(start=True)
    run.ui.panels.assert_not_called()


def test_start_opt_in_and_title(run):
    run.ui.panels.return_value = [view(cc.MENU)]
    with pytest.raises(TargetRuntimeError):
        run.run()
    run.ui.read.return_value = [widget("其他玩法")]
    with pytest.raises(TargetRuntimeError):
        run.run(start=True)
    run.ui._request.assert_not_called()


def test_slow_first_load_polls_only_panels_after_one_start(run):
    menu, hud, beans = map(view, (cc.MENU, cc.MAIN, cc.BEANS))
    run.start_round = Mock()
    run.ui.panels.side_effect = [
        [menu], TargetRuntimeError("umg_root", "transition"),
        TargetRuntimeError("public_host_rejected", "transition", {"reason": "COFFEE_READ_FAILED"}),
        [hud, beans], TargetRuntimeError("umg_root", "lost during round"),
    ]
    run.ui.send.return_value = "wait"
    with pytest.raises(TargetRuntimeError, match="lost during round"):
        run.run(start=True, stage=7)
    run.start_round.assert_called_once_with(menu, "daily")
    assert run.ui.panels.call_count == 5


def test_scene_mismatch_during_start_is_terminal(run):
    run.start_round = Mock()
    run.ui.panels.side_effect = [
        [view(cc.MENU)], TargetRuntimeError("public_host_rejected", "changed", {"reason": "SCENE_CHANGED"}),
    ]
    with pytest.raises(TargetRuntimeError, match="changed"):
        run.run(start=True, stage=7)
    run.start_round.assert_called_once()
    run.ui.send.assert_not_called()


@pytest.mark.parametrize("kind,op", [(cc.FROTH, "froth"), (cc.HEAT, "heat")])
def test_gauge_single_bounded_operation(run, kind, op):
    run.ui.send.side_effect = ["wait", "dispatched", "unknown"]
    assert not run._gauge(op, view(kind))
    assert run._gauge(op, view(kind))
    with pytest.raises(TargetRuntimeError):
        run._gauge(op, view(kind))
    assert run.ui.send.call_args_list == [call(op, view(kind))] * 3


def test_reject_arbitrary_paths_and_unconfirmed_writes(run):
    with pytest.raises(ValueError):
        cc.select(run.ui, view(cc.RESULT))
    run.ui.send.assert_not_called()
    run.ui.send.side_effect = TargetRuntimeError("input_result_unknown", "lost")
    with pytest.raises(TargetRuntimeError):
        cc.select(run.ui, view(cc.BEANS))
    run.ui.send.assert_called_once()


# The fixture only models visible UI events. Selection is changed by fake
# buttons, so a missing binding exercises the post-click verification path.
_LUA = """
local function node(name, kind)
 local n={ name=name, kind=kind or name, children={}, Slot={GetZOrder=function() return 1 end} }
 function n:GetName() return self.name end
 function n:GetClass() return {GetName=function() return self.kind end} end
 function n:GetChildrenCount() return #self.children end
 function n:GetChildAt(i) return self.children[i+1] end
 function n:IsVisible() return not self.hidden end
 function n:GetIsEnabled() return not self.disabled end
 function n:GetRenderOpacity() return self.opacity or 1 end
 function n:IsA() return true end
 function n:GetText() return self.name end
 return n
end
local main=node('SPGameMainWidget')
root=node('root')
main.WidgetTree={RootWidget=root}
local layer=node('CanvasPanel_LayerDefault')
layer.Slot.GetZOrder=function()return 14 end
root.children={layer}
panel=node('UMG_CoffeeMake_Round_Select_1_C_123','UMG_CoffeeMake_Round_Select_1_C')
layer.children={panel}
clicks=0
nexts=0
local wrap=node('Next')
wrap.Text_Info=node('下一步')
wrap.Btn_ClickArea=node('submit')
wrap.Btn_ClickArea.OnClicked={Broadcast=function() nexts=nexts+1 end}
recipe={ID=42,IngreID=32,Cup=2,AddInsList={52,57}}
controller={bIsShow=true,SelectedIngreID=0,SelectedCupSizeIndex=0,CoffeeIngreIndexMap={31,32,33},
 SelectedInsIDsByGroup={{},{}},GroupList={{InsList={{ID=51},{ID=52}}},{InsList={{ID=57}}}},
 GroupEntryRange={{StartIndex=2},{StartIndex=5}},UnlockAddInsIDList={[52]=true,[57]=true}}
order={ID=1,OrderID=42,RemainingMS=10000}
data={ActiveOrderList={order},GameplayMode=1,StepResultList={{StepResult={IngreID=32,CupInt=2}}}}
step={StepType=2}
local sm={GetCoffeeMakeProcessV2=function()return {ProcessData=data,CurrentStepInstance=step} end,
 ViewModel={GetWidgetLuaObjectByUserWidget=function()return controller end}}
_SP={UIManager={GetMainWidget=function()return main end},ModuleManager={GetSubModule=function()return sm end},
 DataManager={DataTableMap={C_CoffeeOrder={[42]=recipe}}}}
UE={UButton={StaticClass=function()return {} end}}
local list=node('list')
panel.Ingredient_Main=node('Ingredient_Main')
panel.Ingredient_Main.CustomView_ingredient=list
panel.Ingredient_Main.Btn_Next=wrap
entries={}
function list:GetListItems()return 8 end
function list:GetEntryWidgetFromItem(i) return entries[i] end
function item(i,callback)
 local w=node('card')
 w.Panel_Lock=node('lock')
 w.Panel_Lock.hidden=true
 w.Text_Title=node('title')
 w.Btn_Click=node('hit')
 w.Btn_Click.opacity=0
 w.Btn_Click.OnClicked={Broadcast=function()clicks=clicks+1 callback() end}
 entries[i]=w
end
item(2,function()controller.SelectedIngreID=32 end)
item(6,function()controller.SelectedCupSizeIndex=2 end)
function extras()
 panel.kind='UMG_CoffeeMake_Round_Select_2_C'
 panel.name=panel.kind..'_123'
 item(2,function()controller.SelectedInsIDsByGroup[1][52]=true end)
 item(4,function()controller.SelectedInsIDsByGroup[2][57]=true end)
end
"""


@pytest.fixture
def game(run):
    runtime = pytest.importorskip("lupa.lua54").LuaRuntime()
    runtime.execute(_LUA)

    run.ui = simulated_ui(runtime, run.target)
    run.ui.panels()
    return runtime


def test_handoff_waits_for_distinct_live_order_and_bean_step(run, game):
    beans = view(cc.BEANS)
    for change in ("order.ID=1", "data.ActiveOrderList={}",
                   "data.ActiveOrderList={order} order.ID=2 step.StepType=3",
                   "step.StepType=2 controller.bIsShow=false"):
        game.execute(change)
        assert cc.select(run.ui, beans, previous=1) is None
        assert game.globals().clicks == game.globals().nexts == 0
    game.execute("controller.bIsShow=true")
    assert cc.select(run.ui, beans, previous=1)[0] == 2
    assert game.globals().nexts == 1


def test_stale_cup_on_first_frame_is_not_reselected(run, game):
    game.execute("order.ID=2 controller.SelectedCupSizeIndex=1")
    assert cc.select(run.ui, view(cc.BEANS), previous=1) is None
    assert game.globals().clicks == game.globals().nexts == 0
    game.execute("controller.SelectedCupSizeIndex=0")
    assert cc.select(run.ui, view(cc.BEANS), previous=1)[0] == 2
    assert game.globals().nexts == 1


def test_froth_uses_current_gauge_and_ignores_feedback(run, game):
    game.execute("""
panel.kind='UMG_CoffeeMake_QTE_3_New_C'
panel.name=panel.kind..'_123'
controller.GameStatus=2
controller.CursorPositionY=-340
controller.PerfectZoneCenter=-400
controller.PerfectZoneHalfWidth=44
controller.Score=0
""")
    panel = run.ui.panel(cc.FROTH)
    assert run.ui.send("froth", panel) == "wait"
    game.execute("controller.CursorPositionY=-405")
    assert run.ui.send("froth", panel) == "tap"
    game.execute("controller.bScoreInterping=true")
    assert run.ui.send("froth", panel) == "wait"


@pytest.mark.parametrize("outgoing", [cc.HEAT, cc.FROTH, cc.EXTRAS])
def test_next_order_during_previous_panel_fade(monkeypatch, run, outgoing):
    hud, beans, extras, result = map(view, (cc.MAIN, cc.BEANS, cc.EXTRAS, cc.RESULT))
    run.ui.panels.side_effect = [
        [hud, beans], [hud, beans], [hud, beans, extras], [hud, extras],
        [hud, view(outgoing), beans], [hud, extras, beans], [hud, extras], [hud, result],
    ]
    first, second = (1, 42, 32, 2, ()), (2, 42, 32, 2, ())
    choose = Mock(side_effect=[first, first, second, second])
    monkeypatch.setattr(cc, "select", choose)
    run.finish = Mock(return_value={"mode": "daily"})
    run.settle = Mock()
    run.run()
    assert choose.call_args_list == [
        call(run.ui, beans, 0, cc.PeakGoal()), call(run.ui, extras, 1, cc.PeakGoal()),
        call(run.ui, beans, goal=cc.PeakGoal(), previous=1), call(run.ui, extras, 2, cc.PeakGoal()),
    ]
    assert run.submitted == 2


def test_dynamic_card_buttons_and_readback(run, game):
    ticket = cc.select(run.ui, view(cc.BEANS))
    assert ticket == (1, 42, 32, 2, (52, 57))
    assert game.globals().clicks == 2 and game.globals().nexts == 1
    game.execute("extras()")
    run.ui.panels()
    assert cc.select(run.ui, view(cc.EXTRAS), 1) == ticket
    assert game.globals().clicks == 4 and game.globals().nexts == 2


@pytest.mark.parametrize("change", ["entries[6].Panel_Lock.hidden=false", "entries[2].disabled=true",
                                    "order.RemainingMS=10", "entries[2].Btn_Click.hidden=true"])
def test_preflight_all_cards_before_click(run, game, change):
    game.execute(change)
    assert cc.select(run.ui, view(cc.BEANS)) is None
    assert game.globals().clicks == 0 and game.globals().nexts == 0


@pytest.mark.parametrize("change", ["order.ID=2", "controller.SelectedInsIDsByGroup[1][51]=true",
                                    "entries[4].Btn_Click.OnClicked.Broadcast=function()end"])
def test_expiry_or_missing_confirmation_prevents_next(run, game, change):
    game.execute("extras() " + change)
    run.ui.panels()
    with pytest.raises(TargetRuntimeError):
        cc.select(run.ui, view(cc.EXTRAS), 1)
    assert game.globals().nexts == 0



def test_peak_limits_use_matched_count_not_pending_or_expired(run, game):
    game.execute("data.GameplayMode=2 data.MatchedOrderCount=50")
    assert cc.select(run.ui, view(cc.BEANS), goal=cc.PeakGoal(value=50)) == "limit"
    assert game.globals().clicks == 0
    assert cc.select(run.ui, view(cc.BEANS), goal=cc.PeakGoal(value=51))[0] == 1
    assert game.globals().nexts == 1


def test_daily_not_limited(run, game):
    game.execute("data.MatchedOrderCount=50")
    assert cc.select(run.ui, view(cc.BEANS), goal=cc.PeakGoal(value=1))[0] == 1


def test_score_and_order_limit_are_independent(run, game):
    game.execute("data.GameplayMode=2 data.MatchedOrderCount=120 data.Score=3001")
    for goal in (cc.PeakGoal("分数", 3000), cc.PeakGoal("单量", 120)):
        assert cc.select(run.ui, view(cc.BEANS), goal=goal) == "limit"
    assert game.globals().clicks == 0
    assert cc.select(run.ui, view(cc.BEANS), goal=cc.PeakGoal("单量", 121))[0] == 1


def test_lower_score_exits_without_claim_and_resets_history(run):
    menu, hud, result = map(view, (cc.MENU, cc.MAIN, cc.RESULT))
    run.ui.panels.side_effect = [[menu], [hud, result]]
    run.start_round = Mock()
    run.orders.append([1])
    run.submitted = 1
    report = dict(mode="peak", score=2900, matched=12, passed=True)
    run.finish = Mock(return_value=report)
    run.settle = Mock()
    run.run(start=True, stage=0, settlement="领取", goal=cc.PeakGoal("分数", 3000))
    run.settle.assert_called_once_with(result, report, "退出", None)
    assert run.submitted == 0 and not run.orders


def test_unexpected_daily_price_prevents_claim(run, monkeypatch):
    result = view(cc.RESULT)
    run.ui.send.return_value = "188"
    monkeypatch.setattr(cc, "claim_reward", Mock())
    run.ui.panels.return_value = [result, view(cc.MAIN)]
    run.ui.read.return_value = [widget("跳过并退出"), widget("领取奖励"), None, price_text(15)]
    with pytest.raises(TargetRuntimeError) as exc:
        run.settle(result, dict(mode="daily", passed=True), "领取", expected_cost=4)
    assert exc.value.code == "coffee_cost"
    cc.claim_reward.assert_not_called()


@pytest.mark.parametrize("n", [True, 0, -1, 1.5])
def test_invalid_goal_stops_before_start(run, n):
    with pytest.raises(TargetRuntimeError):
        run.run(start=True, goal=cc.PeakGoal(value=n))
    run.ui.panels.assert_not_called()


def test_wait_for_timer_never_plays_extra_orders(monkeypatch, run):
    run.settle = Mock(side_effect=lambda view, report, settlement, cost: report)
    hud, beans, result = map(view, (cc.MAIN, cc.BEANS, cc.RESULT))
    run.ui.panels.side_effect = [[hud, beans]] * 75 + [[hud, result]]
    choose = Mock(return_value="limit")
    monkeypatch.setattr(cc, "select", choose)
    run.finish = Mock(return_value={"matched": 42})
    assert run.run(goal=cc.PeakGoal(value=42), end_at_goal=False) == {"matched": 42}
    choose.assert_called_once_with(run.ui, beans, 0, cc.PeakGoal(value=42))
    assert not any(c.args[0] in ("heat","froth","pause_peak") for c in run.ui.send.call_args_list)
    run.ui._request.assert_not_called()


@pytest.mark.parametrize("peak", [True, False])
def test_start_active_page_only(monkeypatch, run, peak):
    visible = widget()
    hidden = widget(visible=False)
    run.ui.read.side_effect = [[widget("咖啡工坊")],
                               [hidden if peak else visible, visible if peak else hidden, widget("峰值营业")]]
    run.ui.send.return_value = "true"
    menu = view(cc.MENU)
    run.start_round(menu)
    path = "EndlessMode.Btn_Challenge" if peak else "BusinessModel.Btn_Level"
    run.ui._request.assert_called_once_with(menu, (path,), label="开始制作", click=True)


def test_end_peak_waits_for_new_popup_and_settlement(monkeypatch, run):
    run.settle = Mock(side_effect=lambda view, report, settlement, cost: report)
    hud, beans, pause, dialog, result = map(view, (cc.MAIN, cc.BEANS, cc.PAUSE, cc.DECISION, cc.RESULT))
    base = [hud, beans]
    run.ui.panels.side_effect = [
        base, base, base, base + [pause], base + [pause],
        base + [pause, dialog], base + [pause, dialog], [hud, result],
        [hud, result], [hud, result],
    ]
    select = Mock(return_value="limit")
    leave = Mock(return_value="dispatched")
    monkeypatch.setattr(cc, "select", select)
    monkeypatch.setattr(cc, "leave_peak", leave)
    run.ui.send.side_effect = ["dispatched", "40000001/29154/100/100/0/284854/-1/2"]
    run.ui.read.return_value = [widget("29154"), widget("100")]
    report = run.run(goal=cc.PeakGoal(value=100), settlement="领取")
    run.settle.assert_called_once_with(result, report, "领取", None)
    assert report["mode"] == "peak" and report["score"] == 29154 and report["stars"] is None
    assert report["matched"] == 100 and report["passed"]
    run.ui.send.assert_any_call("pause_peak", beans, metric=0, goal=100)
    assert leave.call_args_list == [call(run.ui, pause, cc.PeakGoal()), call(run.ui, dialog, cc.PeakGoal())]
    select.assert_called_once()


def test_end_peak_no_confirm_of_existing_dialog(monkeypatch, run):
    leave = Mock()
    monkeypatch.setattr(cc, "leave_peak", leave)
    run.ui.panels.return_value = [view(cc.MAIN), view(cc.BEANS), view(cc.DECISION)]
    with pytest.raises(TargetRuntimeError):
        run.end_peak(cc.PeakGoal(value=30))
    assert not any(c.args[0] in ("heat","froth","pause_peak") for c in run.ui.send.call_args_list)
    leave.assert_not_called()


def test_end_peak_does_not_repeat_on_timeout(monkeypatch, run):
    leave = Mock(return_value="dispatched")
    monkeypatch.setattr(cc, "leave_peak", leave)
    base = [view(cc.MAIN), view(cc.BEANS)]
    run.ui.panels.side_effect = [base] + [base + [view(cc.PAUSE)]] * 180
    with pytest.raises(TargetRuntimeError) as exc:
        run.end_peak(cc.PeakGoal(value=10))
    assert exc.value.code == "coffee_exit_timeout"
    leave.assert_called_once()
    run.ui.send.assert_called_once_with("pause_peak", base[1], metric=0, goal=10)


def test_peak_label_and_count_must_match(monkeypatch, run):
    run.ui.send.return_value = "40000001/29154/100/100/0/284854/-1/2"
    run.ui.panels.return_value = [view(cc.RESULT)]
    run.ui.read.return_value = [widget("29154"), widget("99")]
    with pytest.raises(TargetRuntimeError) as exc:
        run.finish(view(cc.RESULT))
    assert exc.value.code == "coffee_score"


def test_invalid_settlement_cannot_start(run):
    with pytest.raises(TargetRuntimeError):
        run.run(start=True, settlement="重新挑战")
    run.ui.panels.assert_not_called()


def price_text(n):
    return widget(f'消耗：<img id="Icon_Stamina_IntelCenter"/><S_White20>{n}</>')


@pytest.mark.parametrize("mode,choice,passed,price", [
    ("daily", "退出", True, 0), ("daily", "领取", True, 6),
    ("peak", "退出", True, 0), ("peak", "领取", True, 100), ("peak", "领取", False, 0),
])
def test_settlement_paths(monkeypatch, run, mode, choice, passed, price):
    result = view(cc.RESULT if passed else cc.FAILED)
    report = dict(mode=mode, score=29154, matched=100, passed=passed)
    run.ui.panels.return_value = [view(cc.MAIN), result]
    hidden = widget(visible=False)
    rows = []
    if mode == "peak":
        rows.append([hidden, hidden, widget("点击空白处继续"), hidden])
    if passed:
        rows.append([widget("跳过并退出"), widget("领取奖励"), hidden, price_text(price or 6)])
    if price or not passed:
        rows.append([widget("退出"), hidden, hidden, hidden])
    rows.append([widget("咖啡工坊"), widget("开始制作"), hidden])
    if mode == "peak":
        rows.append([widget("咖啡工坊"), hidden, widget("峰值营业")])
    run.ui.read.side_effect = rows
    run.ui.panel.return_value = view(cc.MENU)
    run.ui.send.side_effect = ["287", str(287-price), "dispatched"]
    monkeypatch.setattr(cc, "continue_peak", Mock(return_value="dispatched"))
    monkeypatch.setattr(cc, "claim_reward", Mock(return_value="dispatched"))
    out = run.settle(result, report, choice)
    assert out["state"] == "menu" and out["claimed"] == bool(price) and out["stamina_cost"] == price
    assert cc.claim_reward.call_count == int(bool(price))
    assert cc.continue_peak.call_count == int(mode == "peak")
    assert sum(c.args[0] == "to_peak" for c in run.ui.send.call_args_list) == int(mode == "peak")
    label = "退出" if price or not passed else "跳过并退出"
    run.ui.click.assert_called_once_with(result, "Btn_Dark_1", label=label, expect_panel=cc.MENU, timeout=9)
    run.ui.check_button.assert_called_once()


@pytest.mark.parametrize("confirmed,expected", [(False, "coffee_settle_timeout"), (True, "coffee_claim_unknown")])
def test_unverified_claim_never_repeated(monkeypatch, run, confirmed, expected):
    result = view(cc.RESULT)
    report = dict(mode="peak", score=29154, matched=100, passed=True)
    run.ui.panels.return_value = [result, view(cc.MAIN)]
    offer = [widget("跳过并退出"), widget("领取奖励"), None, price_text(100)]
    run.ui.read.side_effect = [offer, [widget("退出"), None, None, None]] if confirmed else [offer] * 90
    run.ui.send.return_value = "287"
    monkeypatch.setattr(cc, "claim_reward", Mock(return_value="dispatched"))
    with pytest.raises(TargetRuntimeError) as exc:
        run.settle(result, report, "领取")
    assert exc.value.code == expected
    cc.claim_reward.assert_called_once()
    run.ui.click.assert_not_called()


@pytest.mark.parametrize("mode,price,balance", [("peak", 102, 200), ("peak", 100, 99),
                                                ("daily", 21, 200), ("peak", 3, 100)])
def test_invalid_cost_stops_before_dispatch(monkeypatch, run, mode, price, balance):
    with pytest.raises(TargetRuntimeError):
        cc.claim_reward(run.ui, view(cc.RESULT), dict(mode=mode, passed=True), price, balance)
    run.ui.send.assert_not_called()
