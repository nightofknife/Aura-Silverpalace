"""End-to-end growth orchestration with game boundaries replaced by local receipts."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from plans.silver_city.src.services.growth import resources, service, skill_ui
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot
from plans.silver_city.src.services.growth.supply_flow import AutoSupply, Limits
from plans.silver_city.src.services.shop_exchange import COIN

BASIC, LOW, MID, HIGH = 14020001, 14030001, 14040001, 14050001
FLUID, STANDARD, HERB, BOOK = 11740001, 14300001, 41030001, 11201002


@pytest.fixture
def game(monkeypatch, tmp_path):
    role = Role(1501, "甲", 20, 0, 0, 20, 5, 1)
    costs = {1: 20, LOW: 2, FLUID: 2, HERB: 5}
    cat = Catalog(1, {BOOK: 5000}, {}, {(5, lv): (5000, 10) for lv in range(20, 31)},
                  (20, 30), (1,), {(1, 0): costs})
    stock = {1: 500, BOOK: 10, HERB: 5, FLUID: 2, STANDARD: 0, COIN: 5000,
             BASIC: 6, LOW: 0, MID: 0, HIGH: 0}
    state = SimpleNamespace(value=Snapshot("acct", 1, {1501: role}, stock))
    reader = SimpleNamespace(catalog=cat, snapshot=lambda: state.value)
    ui = Mock()
    ui.menu.origin = None
    ui.menu.location.return_value = "world"
    def enter():
        ui.menu.location.return_value = "destination"
    def leave(*, to_world):
        assert to_world and ui.menu.location.return_value == "destination"
        ui.menu.location.return_value = "world"
    def world(r):
        assert r is reader and ui.menu.location.return_value == "world"
    ui.enter.side_effect = enter
    ui.leave.side_effect = leave
    ui.ensure_world.side_effect = lambda: setattr(ui.menu.location, "return_value", "world")
    def update(gained, spent):
        counts = Counter(state.value.stock)
        counts.update(gained)
        counts.subtract(spent)
        assert min(counts.values()) >= 0
        state.value = replace(state.value, stock=dict(counts))
    def commit(before, step, op):
        assert op == "confirm" and before == state.value
        update({}, step.spend)
        state.value = replace(state.value, roles={**state.value.roles, step.before.id: step.after})
    ui.action.side_effect = commit
    monkeypatch.setattr(service, "CharacterUI", lambda r: ui)
    monkeypatch.setattr(skill_ui, "SkillUI", lambda r: ui)
    monkeypatch.setattr(service, "_world", Mock(side_effect=world))
    monkeypatch.setattr(resources, "_world", Mock(side_effect=world))
    call = Mock()
    monkeypatch.setattr(resources, "run_resource_task", call)
    def run(mode="execute", goals=None, **kwargs):
        return service.run(reader, mode, [(1501, 21)] if goals is None else goals, auto_supply=True,
                           config="bound", directory=tmp_path, **kwargs)
    return SimpleNamespace(run=run, state=state, reader=reader, cat=cat, stock=stock, ui=ui,
                           call=call, update=update, directory=tmp_path)


def receipt(gained=None, spent=None, *, status="completed", reason="completed", **extra):
    return dict(gained=gained or {}, spent=spent or {}, status=status, reason=reason,
                returned_to_world=True, **extra)


def test_plan_preview_and_legacy_do_not_submit(game):
    for mode in ("plan", "preview", "save"):
        report = game.run(mode, max_energy=240)
        assert report["next_supply"] == dict(role=1501, source="synthesize_materials",
                                              params=dict(targets={LOW: 2}, budget={BASIC: 6}))
        assert report["energy_spent"] == 0
    assert service.run(game.reader, "execute", [], directory=game.directory)["reason"] == "blocked"
    game.call.assert_not_called()
    game.ui.action.assert_not_called()


def test_whole_chain_then_resume_does_not_repeat(game):
    game.ui.menu.location.return_value = "destination"
    def dispatch(cfg, source, **params):
        assert cfg == "bound" and params["reader"] is game.reader
        assert source == "synthesize_materials" and params["preview"] is False
        assert params["budget"] == {BASIC: 6}
        game.update({LOW: 2}, {BASIC: 6})
        return receipt({LOW: 2}, {BASIC: 6})
    game.call.side_effect = dispatch
    report = game.run(max_energy=240)
    assert report["reason"] == "complete" and len(report["completed"]) == 2
    assert not report["energy_spent"] and not report["coins_spent"]
    assert game.state.value.roles[1501].level == 21
    assert game.ui.leave.call_args_list == [call(to_world=True), call(to_world=True)]
    assert report["returned_to_world"] and game.ui.menu.location.return_value == "world"
    again = game.run(goals=[], max_energy=240)
    assert again["completed"] == again["supplies"] == []
    assert again["returned_to_world"] and game.ui.leave.call_count == 2
    assert game.ui.action.call_count == 2 and game.call.call_count == 1


@pytest.mark.parametrize("budget,copies", [(0, 0), (29, 0), (30, 1), (59, 1), (240, 8)])
def test_cumulative_energy_bound_per_invocation(game, budget, copies):
    game.stock.update({LOW: 2, BOOK: 0})
    def farm(cfg, source, **params):
        assert source == "farm_dungeon_materials"
        assert params["target_xp"] == 5000
        assert params["budget"] == {resources.ENERGY: 30} and params["reserve_energy"] == 60
        game.update({BOOK: 1}, {})
        return receipt({BOOK: 1}, {resources.ENERGY: 30})
    game.call.side_effect = farm
    report = game.run(goals=[(1501, 30)], max_energy=budget, reserve_energy=60)
    assert report["energy_spent"] == 30 * copies and report["energy_spent"] <= budget
    assert game.call.call_count == copies
    assert game.state.value.roles[1501].level == 20 + copies


@pytest.mark.parametrize("option", [dict(max_energy=-1), dict(max_energy=True), dict(max_energy=20.5),
                                     dict(reserve_energy=-1), dict(max_hunts=-1), dict(max_hunts=146),
                                     dict(max_hunts=0.0), dict(claim_rewards=1)])
def test_invalid_options(game, option):
    with pytest.raises(ValueError):
        game.run(**option)
    game.call.assert_not_called()
    game.ui.action.assert_not_called()


def test_all_sources_share_a_single_account_and_replan(game):
    game.stock.update({BASIC: 0, FLUID: 0, STANDARD: 1, HERB: 0, COIN: 20})
    game.cat.recipes[1, 0][FLUID] = 3
    calls = []
    def dispatch(config, source, **opts):
        assert opts["reader"] is game.reader and opts["preview"] is False
        calls.append(source)
        if source == "daily_rewards":
            game.update({HERB: 1}, {})
            return receipt({HERB: 1})
        if source == "collect_materials":
            assert opts["targets"] == {HERB: 4}
            game.update({HERB: 3}, {})
            return receipt({HERB: 3}, status="partial", reason="route_incomplete")
        if source == "hunt_materials":
            assert opts["max_hunts"] == 2 and opts["accept_ingredients"] and opts["targets"] == {LOW: 2}
            game.update({LOW: 1, BASIC: 3}, {})
            return receipt({LOW: 1, BASIC: 3}, status="partial", reason="ingredients_ready",
                           details={"receipts": [{"gain": [3, 1, 0, 0]}]})
        if source == "synthesize_materials":
            assert opts["budget"] == {BASIC: 3} and opts["targets"] == {LOW: 1}
            game.update({LOW: 1}, {BASIC: 3})
            return receipt({LOW: 1}, {BASIC: 3})
        if source == "convert_materials":
            assert opts["budget"] == {STANDARD: 1}
            game.update({FLUID: 1}, {STANDARD: 1})
            return receipt({FLUID: 1}, {STANDARD: 1})
        if source == "farm_dungeon_materials":
            assert opts["budget"] == {resources.ENERGY: 30} and opts["targets"] == {FLUID: 2}
            game.update({FLUID: 2}, {})
            return receipt({FLUID: 2}, {resources.ENERGY: 30})
        assert source == "shop_exchange" and opts["budget"] == {COIN: 40}
        assert opts["targets"] == {HERB: 1} and opts["max_stamina"] == 5 and opts["coin_source"] == "red_vine"
        game.update({HERB: 1, COIN: 50}, {COIN: 40})
        return receipt({HERB: 1}, {COIN: 40}, funding=dict(stamina_spent=5, gained=50))
    game.call.side_effect = dispatch
    result = game.run(max_energy=30, max_coins=40, max_stamina=5, coin_source="red_vine",
                      claim_rewards=True, max_hunts=2)
    assert result["reason"] == "complete" and len(result["purchases"]) == 1
    assert result["energy_spent"] == 30 and result["coins_spent"] == 40
    assert result["stamina_spent"] == 5 and result["hunts_completed"] == 1
    assert calls == ["daily_rewards", "collect_materials", "hunt_materials", "synthesize_materials",
                     "convert_materials", "farm_dungeon_materials", "shop_exchange"]


def test_buy_only_missing_inputs_for_top_tier_and_account_for_intermediates(game):
    game.cat.recipes[1, 0] = {1: 20, HIGH: 2}
    game.stock.update({LOW: 1, BASIC: 6, MID: 2})
    def dispatch(config, source, **opts):
        if source == "shop_exchange":
            assert opts["targets"] == {MID: 3}
            game.update({MID: 3}, {COIN: 1080})
            return receipt({MID: 3}, {COIN: 1080})
        assert source == "synthesize_materials" and opts["targets"] == {HIGH: 2}
        assert opts["budget"] == {MID: 6, LOW: 3, BASIC: 6}
        game.update({HIGH: 2}, {MID: 5, LOW: 1, BASIC: 6})
        return receipt({HIGH: 2}, opts["budget"])
    game.call.side_effect = dispatch
    report = game.run(max_coins=1080, max_hunts=0)
    assert report["coins_spent"] == 1080 and report["reason"] == "complete"
    assert game.call.call_count == 2


def test_priority_and_world_gate_before_spending(game):
    first = game.state.value.roles[1501]
    second = replace(first, id=1502, level=20, stage=1, cap=30)
    game.state.value.roles[1502] = second
    flow = AutoSupply(Limits(max_energy=240, max_coins=500))
    goals = [(1501, 21), (1502, 21)]
    assert flow.choose(goals, game.state.value, game.cat)["role"] == 1501
    game.state.value = replace(game.state.value, world=0)
    report = game.run(goals=goals, max_energy=240, max_coins=500, claim_rewards=True)
    assert report["goals"][0]["reason"] == "world_level" and report["goals"][1]["level"] == 21
    game.call.assert_not_called()


@pytest.mark.parametrize("case", ["return", "mutated", "delta", "partial", "pending", "budget", "timeout"])
def test_uncertain_receipt_blocks_all_retries(game, case):
    def dispatch(config, source, **opts):
        if case == "timeout":
            raise TimeoutError
        game.update({LOW: 2 if case != "delta" else 1}, {BASIC: 6})
        result = receipt({LOW: 2}, {BASIC: 6 if case != "budget" else 7})
        if case == "return":
            result["returned_to_world"] = False
        elif case == "mutated":
            game.state.value = replace(game.state.value, account="another")
        elif case == "pending":
            result["pending"] = {"stage": "unknown"}
        elif case == "partial":
            result["status"] = "partial"
        return result
    game.call.side_effect = dispatch
    with pytest.raises((ValueError, TimeoutError)):
        game.run()
    game.state.value = replace(game.state.value, account="acct")
    with pytest.raises(ValueError, match="未确认"):
        game.run()
    assert game.call.call_count == 1 and not game.ui.action.called
    pending = service.run(game.reader, "inspect", [], directory=game.directory)["pending"]
    assert pending["supply"]["source"] == "synthesize_materials"
    assert service.run(game.reader, "reconcile", [], directory=game.directory)["verified"] is False


def test_rejected_shop_no_loop_or_excess_input(game):
    game.stock[BASIC] = 0
    game.call.return_value = receipt(status="blocked", reason="商品未上架")
    result = game.run(max_hunts=0, max_coins=100)
    assert result["reason"] == "blocked" and result["coins_spent"] == 0
    assert game.call.call_count == 1 and not game.ui.action.called


def test_no_incidental_currency_loop_for_experience(game):
    game.stock.update({BOOK: 0, LOW: 2})
    def train(config, source, **kwargs):
        game.update({1: 200}, {})
        return receipt({1: 200}, {resources.ENERGY: 30}, status="partial", reason="no_progress")
    game.call.side_effect = train
    result = game.run(max_energy=240)
    assert result["energy_spent"] == 30 and result["reason"] == "blocked"
    assert game.call.call_count == 1


def test_already_at_target_in_world_does_not_open_menus(game):
    report = game.run(goals=[(1501, 20)], claim_rewards=True, max_energy=240)
    assert report["reason"] == "complete" and not report["completed"] and report["returned_to_world"]
    game.call.assert_not_called()
    game.ui.enter.assert_not_called()
    game.ui.leave.assert_not_called()
    game.ui.ensure_world.assert_not_called()


@pytest.mark.parametrize("start", ["destination", "main_menu"])
@pytest.mark.parametrize("mode", ["preview", "execute"])
@pytest.mark.parametrize("level,reason", [(20, "complete"), (21, "blocked")])
def test_empty_queue_leaves_known_start_page(game, start, mode, level, reason):
    game.ui.menu.location.return_value = start
    game.stock[BASIC] = 0
    result = game.run(mode, goals=[(1501, level)], max_hunts=0)
    assert result["reason"] == reason and result["returned_to_world"]
    assert game.ui.menu.location.return_value == "world"
    assert game.ui.leave.call_count == int(start == "destination")
    assert game.ui.ensure_world.call_count == int(start == "main_menu")
    game.ui.enter.assert_not_called()
    game.call.assert_not_called()
    game.ui.action.assert_not_called()


@pytest.mark.parametrize("mode", ["inspect", "plan", "save"])
def test_passive_modes_do_not_change_screens(game, mode):
    game.ui.menu.location.return_value = "destination"
    result = game.run(mode, goals=[] if mode == "inspect" else [(1501, 20)])
    assert "returned_to_world" not in result
    assert not game.ui.mock_calls
    service._world.assert_not_called()


def test_blocked_supply_does_not_restore_character_screen(game):
    game.ui.menu.location.return_value = "destination"
    game.stock[BASIC] = 0
    game.call.return_value = receipt(status="blocked", reason="exhausted", details=dict(receipts=[]))
    result = game.run()
    assert result["reason"] == "blocked" and result["returned_to_world"]
    game.ui.leave.assert_called_once_with(to_world=True)
    game.ui.enter.assert_not_called()


def test_unknown_screen_or_failed_world_probe_cannot_report_success(game):
    game.ui.menu.location.return_value = "destination"
    game.ui.leave.side_effect = ValueError("有未知弹窗")
    with pytest.raises(ValueError, match="未知弹窗"):
        game.run(goals=[(1501, 20)])
    game.ui.leave.assert_called_once_with(to_world=True)
    game.ui.menu.location.return_value = "world"
    service._world.side_effect = ValueError("尚未恢复大世界控制")
    with pytest.raises(ValueError, match="大世界控制"):
        game.run(goals=[(1501, 20)])
    game.ui.enter.assert_not_called()
    game.ui.action.assert_not_called()
