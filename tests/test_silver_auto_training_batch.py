"""Replay the ordinary paid training flow with a separate simulated growth inventory."""
from contextlib import nullcontext
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import daily_preparation as daily, dungeon_navigation as nav
from plans.silver_city.src.services.combat.solo import SoloOptions
from plans.silver_city.src.services.growth import resources
from plans.silver_city.src.services.growth.planner import Snapshot
from plans.silver_city.src.services.training_public import TrainingUI
from test_silver_daily_preparation import game  # noqa: F401
from test_silver_dungeon_navigation import frame


@pytest.fixture
def supply(game, monkeypatch):
    monkeypatch.setattr(resources, "_world", lambda _: None)
    monkeypatch.setattr(resources, "_session", Mock(return_value=nullcontext(game)))
    monkeypatch.setattr(resources, "sleep", lambda _: None)
    game.lua.execute("initialTier=1 expectedTier=3 doubleDefault=true")
    game.frames = [False, True, False, True] * 8

    def snapshot():
        copies = game.lua.execute("local n=0 for _,i in ipairs(rates) do n=n+i end return n")
        return Snapshot("account", 1, {}, {1: copies * 1600, 11201002: copies * 4})

    reader = SimpleNamespace(snapshot=snapshot)
    return resources.Supply(None, reader, "farm_dungeon_materials", {}, 0, False)


@pytest.mark.parametrize("game", list(resources.TRAINING), indirect=True)
def test_all_training_groups_reuse_entry_and_reconcile_each_round(game, supply):
    rows = []
    result = supply.train_batch(game.group_id, 0, 3, target=3, on_settled=rows.append)
    assert result == dict(rounds=2, copies=3, reason="completed", energy_spent=90,
                          gained={1: 4800, 11201002: 12}, rewards={1: 4800, 11201002: 12})
    resources._session.assert_called_once()
    assert game.operations.count("submit") == 1
    assert game.lua.execute("return admitted,charges,exits,table.concat(rates,',')") == (2, 2, 2, "2,1")
    assert [(r["round"], r["copies"], r["energy_spent"], r["difficulty"], r["gained"]) for r in rows] == [
        (1, 2, 60, 3, {1: 3200, 11201002: 8}), (2, 1, 30, 3, {1: 1600, 11201002: 4})]
    assert supply.spent == {resources.ENERGY: 90}
    assert supply.details["rounds"] == rows


@pytest.mark.parametrize("multiplier,expected", [(1, "1,1,1,1,1,1"), (2, "2,2,2")])
def test_reserve_multiplier_combat_and_payment_progress(game, supply, multiplier, expected):
    options = SoloOptions(auto_skill=False, auto_ultimate=False)
    events = []
    supply.on_resource = lambda kind, row, stage: events.append((kind, row, stage))
    result = supply.train_batch(20101, 60, 3, target=8, multiplier=multiplier, options=options)
    assert result["reason"] == "insufficient_energy" and result["energy_spent"] == 180
    assert result["copies"] == 6 and result["rounds"] == 6 // multiplier
    assert game.lua.execute("return table.concat(rates,','),energy") == (expected, 60)
    assert game.operations.count("submit") == 1
    assert [call.args[1] for call in game.combat.call_args_list] == [options] * result["rounds"]
    for phase in ("paid", "settled"):
        assert [r["energy_after"] for _, r, _ in events if r["phase"] == phase] == [
            240 - (n+1)*30*multiplier for n in range(result["rounds"])]
    assert [(kind, stage, row["round"], row["multiplier"], row["round_energy_spent"])
            for kind, row, stage in events if row["phase"] == "paid"] == [
                ("training", "实战锻炼", i+1, multiplier, 30 * multiplier) for i in range(result["rounds"])]


def test_settled_callback_can_stop_after_one_double_reward(game, supply):
    result = supply.train_batch(20101, 0, 3, target=6, on_settled=lambda _: False)
    assert result["reason"] == "replan" and result["copies"] == 2
    assert game.lua.execute("return admitted,charges,exits,energy") == (1, 1, 1, 180)


@pytest.mark.parametrize("game", [20102, 20401], indirect=True)
def test_untracked_rewards_are_separate_from_growth_inventory(game, supply):
    game.lua.execute("""
        local original=victory
        function victory(copies)
            original(copies)
            panel.controller.DungeonRewardsData={{Item_ID=90000001,ItemNum=copies}}
        end
    """)
    supply.reader.snapshot = lambda: supply.before
    result = supply.train_batch(game.group_id, 0, 3, target=2)
    assert result["gained"] == {} and result["rewards"] == {90000001: 2}
    assert game.lua.execute("return admitted,charges,exits,energy") == (1, 1, 1, 180)


def test_late_inventory_only_repeats_reads(game, supply):
    snapshot = supply.reader.snapshot

    def delayed():
        if supply.reader.snapshot.call_count == 1:
            raise resources.ReadUnavailable("transition")
        return supply.before if supply.reader.snapshot.call_count == 2 else snapshot()

    supply.reader.snapshot = Mock(side_effect=delayed)
    assert supply.train_batch(20101, 0, 3, target=2)["gained"] == {1: 3200, 11201002: 8}
    assert supply.reader.snapshot.call_count == 3
    assert game.operations.count("claim") == 1


@pytest.mark.parametrize("game", [20401], indirect=True)
def test_equipment_still_requires_all_tracked_items(game, supply):
    game.lua.execute("""
        local original=victory
        function victory(copies)
            original(copies)
            panel.controller.DungeonRewardsData={{Item_ID=90000001,ItemNum=copies},{Item_ID=1,ItemNum=3}}
        end
    """)
    supply.reader.snapshot = lambda: supply.before
    with pytest.raises(TargetRuntimeError) as err:
        supply.train_batch(20401, 0, 3, target=4)
    assert err.value.code == "daily_receipt"
    assert err.value.detail["daily_preparation"]["claimed"] is True
    assert err.value.detail["training_progress"]["copies"] == 0
    assert game.operations.count("claim") == 1


def test_early_exit_when_reserve_covers_all_energy(game, supply):
    result = supply.train_batch(20101, 220, 3, target=6)
    assert result == dict(reason="insufficient_energy", rounds=0, copies=0, energy_spent=0,
                          gained={}, rewards={})
    assert game.operations == []


def test_old_single_copy_api_returns_cumulative_gains(game, supply):
    assert supply.train_copy(20101, 0, 3) == {1: 1600, 11201002: 4}
    assert supply.train_copy(20101, 0, 3) == {1: 3200, 11201002: 8}
    assert game.lua.execute("return table.concat(rates,',')") == "1,1"


@pytest.mark.parametrize("failure", ["uncertain_claim", "missing_stock", "account_changed"])
def test_no_third_entry_after_ambiguous_second_round(game, supply, failure):
    rows = []

    def settled(row):
        rows.append(row)
        if failure == "uncertain_claim":
            game.replies["claim"] = None
        elif failure == "missing_stock":
            supply.reader.snapshot = lambda: supply.current
        else:
            supply.reader.snapshot = lambda: Snapshot("other", 1, {}, supply.current.stock)

    with pytest.raises(TargetRuntimeError) as err:
        supply.train_batch(20101, 0, 3, target=6, on_settled=settled)
    assert err.value.detail["training_progress"]["copies"] == 2
    assert len(rows) == 1 and rows == supply.details["rounds"]
    assert game.lua.execute("return admitted,charges,energy") == (2, 2, 120)


@pytest.mark.parametrize("invalid", [dict(target=0), dict(multiplier=True), dict(multiplier=3), dict(options={})])
def test_invalid_settings_never_enter(game, supply, invalid):
    with pytest.raises(TargetRuntimeError):
        supply.train_batch(20101, 0, 3, **{"target": 2, **invalid})
    assert game.operations == []


@pytest.mark.parametrize("step,reply,submitted", [
    ("levels", "X/locked", False), ("enter", None, None), ("claim", None, True),
])
def test_only_pre_entry_failure_marks_challenge_not_submitted(game, supply, step, reply, submitted):
    game.replies[step] = reply
    with pytest.raises(TargetRuntimeError) as err:
        supply.train_batch(20101, 0, 3, target=3)
    assert err.value.detail["daily_preparation"]["challenge_submitted"] is submitted
    assert game.operations.count("enter") == int(submitted is not False)


def test_after_exit_only_reread_blocked_preflight(game, supply):
    def cover(row):
        if row["round"] == 1:
            game.replies["preflight"] = "X/blocked"

    assert supply.train_batch(20101, 0, 3, target=3, on_settled=cover)["copies"] == 3
    assert game.lua.execute("return admitted,charges,exits") == (2, 2, 2)
    assert game.operations.count("submit") == 1


@pytest.fixture
def again(game, monkeypatch):
    """Exercise the public command path with in-memory frames, no host connection or keys."""
    run = daily.DailyRun(game, 20101)
    run._check = Mock()
    run._sampler = Mock(return_value=Mock())
    run._select_level = Mock(return_value=(22, 201011))
    run.ui = run.stage_ui = TrainingUI(SimpleNamespace(info={"write_methods": ["training.act"]}), "paid")
    run.ui.request = Mock()
    run.nav = dict(status="landed", group_id=20101, tab_id=3, marker_cm=(0, 20, 125))
    run.travel = Mock(return_value=run.nav.copy())
    monkeypatch.setattr(nav.DungeonTrip, "run", run.travel)
    monkeypatch.setattr(nav, "monotonic", count(0, 1).__next__)
    return run


def test_reentry_waits_for_control_and_late_prompt_before_interacting(again):
    busy = frame(95)
    busy["interaction"]["evidence"]["busy"] = True
    again._sampler.return_value.stream.side_effect = [[frame(95)], [busy, frame(95)]]
    again.ui.request.side_effect = ["none", "selected|775", "interact", "released"]
    assert again.prepare(Mock(), 2, navigation=again.nav) == (22, 201011)
    assert again._sampler.return_value.stream.call_args_list[0].kwargs["duration_ms"] == 25000
    assert [c.args[0].op for c in again.ui.request.call_args_list] == [
        "prompt", "prompt", "paid_again", "paid_entrance_f"]
    again.travel.assert_not_called()
    again.session.navigate.assert_not_called()


@pytest.mark.parametrize("case", ["gone", "far", "other_floor"])
def test_reentry_uses_one_fresh_route_when_old_marker_is_unusable(again, case):
    state = frame(800 if case == "far" else 95)
    if case == "other_floor":
        state["pose"]["feet_xyz_cm"][2] = 360
    samples = 3 if case == "gone" else 1
    again._sampler.return_value.stream.side_effect = [[state] for _ in range(samples)]
    again.ui.request.side_effect = ["none"] * samples + ["interact", "released"]
    again._approach = Mock(return_value=775)
    assert again.prepare(Mock(), 2, navigation=again.nav) == (22, 201011)
    again.travel.assert_called_once_with("20101")
    again._approach.assert_called_once()


@pytest.mark.parametrize("case", ["ambiguous", "busy", "changed"])
def test_reentry_refuses_uncertain_identity_or_control(again, case):
    state = frame(95, stationary=case == "ambiguous", generation=4 if case == "changed" else 3)
    again._sampler.return_value.stream.side_effect = [[frame(95)], [state]]
    again.ui.request.side_effect = ["none", "ambiguous"]
    with pytest.raises(TargetRuntimeError) as err:
        again.prepare(Mock(), 2, navigation=again.nav)
    assert err.value.code == {"ambiguous": "daily_prompt", "busy": "daily_control", "changed": "daily_changed"}[case]
    again.travel.assert_not_called()
    assert all(not c.args[1] for c in again.ui.request.call_args_list)


@pytest.mark.parametrize("case", ["changed", "stale", "pending", "write_unknown"])
def test_after_exit_only_refresh_stale_instance_before_input(again, case):
    again._sampler.return_value.stream.side_effect = [[frame(95)], [frame(95)]]
    prompts = iter(["selected|775", "selected|775" if case == "stale" else "selected|778"])
    inputs = []

    def request(command, write):
        if command.op == "prompt":
            return next(prompts)
        if command.op == "paid_again":
            assert not write
            if command.args["instance"] == 775:
                return "wait"
            return "X/pending" if case == "pending" else "interact"
        assert write and command.op == "paid_entrance_f"
        inputs.append(command.args["instance"])
        if case == "write_unknown":
            raise TargetRuntimeError("input_result_unknown", "uncertain input")
        return "released"

    again.ui.request.side_effect = request
    if case == "changed":
        assert again.prepare(Mock(), 2, navigation=again.nav) == (22, 201011)
    else:
        with pytest.raises(TargetRuntimeError) as err:
            again.prepare(Mock(), 2, navigation=again.nav)
        assert err.value.code == {"stale": "dungeon_timeout", "pending": "daily_pending",
                                  "write_unknown": "input_result_unknown"}[case]
    assert inputs == ([778] if case in ("changed", "write_unknown") else [])
    again.travel.assert_not_called()
