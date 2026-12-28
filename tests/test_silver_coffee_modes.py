"""Task policy and stopping conditions. No live bridge calls."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import coffee_modes as modes
from plans.silver_city.src.services import coffee_controls as cc


@pytest.fixture
def task(monkeypatch):
    game = Mock()
    game.target.operation.side_effect = nullcontext
    game.ui.session.side_effect = lambda paid: nullcontext()
    game.prepare_entry.return_value = None
    game.balance.return_value = "188"
    game.targets.return_value = "111/111/111/111/111/111/111"
    game.ui.send.side_effect = lambda op, *args: getattr(game, op)()
    t = modes.CoffeeTask(game)
    t._choose = Mock(return_value=6)
    return t


def report(passed=True, fee=0, score=500, matched=5):
    return dict(state="menu", passed=passed, claimed=bool(fee), stamina_cost=fee, score=score, matched=matched)


def test_all_stars_returns_to_world_without_starting(task):
    out = task.run("自动打关", settlement="领取")
    assert out["reason"] == "all_stars" and out["rounds"] == 0
    assert out["state"] == "world"
    task.game.return_to_world.assert_called_once_with()
    task.game.run.assert_not_called()
    task._choose.assert_not_called()
    task.game.ui.session.assert_called_once_with(False)


def test_coin_farm_price_cap_and_failed_round(task):
    assert task.run("自动刷任务", single_cost=4)["reason"] == "cost_changed"
    task.game.run.assert_not_called()
    task._choose.return_value = 4
    task.game.run.return_value = report(passed=False)
    result = task.run("自动刷任务", single_cost=4)
    assert result["reason"] == "reward_unavailable" and result["rounds"] == 1
    assert task.game.run.call_count == 1
    task.game.prepare_entry.assert_not_called()
    task.game.return_to_world.assert_not_called()


def test_rechecks_newly_unlocked_stages_and_never_claims(task):
    task.game.targets.side_effect = [
        "111/101/locked/locked/locked/locked/locked",
        "111/101/locked/locked/locked/locked/locked",
        "111/111/000/locked/locked/locked/locked",
        "111/111/111/111/111/111/111",
    ]
    task.game.run.return_value = report()
    out = task.run("自动打关", settlement="领取")
    assert out["rounds"] == 3 and out["claims"] == 0 and out["reason"] == "all_stars"
    assert [c.kwargs["stage"] for c in task.game.run.call_args_list] == [2, 2, 3]
    assert all(c.kwargs["settlement"] == "退出" for c in task.game.run.call_args_list)


@pytest.mark.parametrize("times,balance,expected,reason", [
    (0, [12, 6, 0], 2, "insufficient_stamina"),
    (2, [100, 94], 2, "count_reached"),
    (4, [6, 0], 1, "insufficient_stamina"),
    (0, [5], 0, "insufficient_stamina"),
])
def test_farm_budget_and_count(task, times, balance, expected, reason):
    task.game.balance.side_effect = balance
    task.game.run.return_value = report(fee=6)
    out = task.run("自动刷任务", stage=3, times=times, settlement="退出")
    assert out["reason"] == reason and out["claims"] == expected and out["stamina_spent"] == expected * 6
    task.game.return_to_world.assert_called_once_with()
    assert task.game.run.call_count == expected
    task.game.ui.session.assert_called_once_with(True)
    for c in task.game.run.call_args_list:
        assert c.kwargs["stage"] == 3 and c.kwargs["settlement"] == "领取" and c.kwargs["cost"] == 6


def test_failed_farm_does_not_count(task):
    task.game.run.side_effect = [report(False), report(fee=6)]
    out = task.run("自动刷任务", stage=4, times=1)
    assert out["rounds"] == 2 and out["claims"] == 1


def test_missing_reward_stops_infinite_farm(task):
    task.game.run.return_value = report()
    out = task.run("自动刷任务", stage=3, times=0)
    assert out["reason"] == "reward_unavailable" and out["rounds"] == 1


def test_locked_level_not_started(task):
    task.game.targets.return_value = "111/111/111/111/111/111/locked"
    assert task.run("自动刷任务", stage=7)["reason"] == "locked"
    task.game.run.assert_not_called()
    task._choose.assert_not_called()
    task.game.return_to_world.assert_called_once_with()


@pytest.mark.parametrize("metric,target", [("单量", 120), ("分数", 3000)])
def test_peak_uses_one_round_metric_not_cumulative(task, metric, target):
    task.game.run.side_effect = [report(matched=70, score=2100), report(matched=51, score=1500),
                                 report(matched=120, score=3005, fee=100)]
    out = task.run("峰值营业刷分", metric=metric, target=target, settlement="领取")
    assert out["rounds"] == 3 and out["claims"] == 1 and out["reason"] == "goal_reached"
    assert task.game.run.call_args.kwargs["goal"] == cc.PeakGoal(metric, target)
    task.game.return_to_world.assert_called_once_with()
    task._choose.assert_not_called()


@pytest.mark.parametrize("mode,extra", [
    ("自动刷任务", {"times": True}), ("自动刷任务", {"times": -1}), ("自动刷任务", {"stage": 0}),
    ("自动刷任务", {"stage": 8}), ("峰值营业刷分", {"target": 0}), ("峰值营业刷分", {"metric": "时长"}),
    ("峰值营业刷分", {"settlement": "重试"}), ("未知", {}),
])
def test_reject_invalid_settings_before_input(task, mode, extra):
    with pytest.raises(TargetRuntimeError):
        task.run(mode, **extra)
    task.game.ensure_menu.assert_not_called()
    task.game.run.assert_not_called()


def test_cancel_stops_before_next_round(task):
    task.game.check_window.side_effect = [None, InterruptedError()]
    task.game.run.return_value = report(fee=6)
    with pytest.raises(InterruptedError):
        task.run("自动刷任务", stage=3, times=0)
    task.game.run.assert_called_once()
    task.game.return_to_world.assert_not_called()


def test_uncertain_settlement_does_not_close(task):
    task.game.run.side_effect = TargetRuntimeError("coffee_claim_unknown", "未确认领取")
    with pytest.raises(TargetRuntimeError):
        task.run("自动刷任务", stage=3)
    task.game.return_to_world.assert_not_called()


def test_unconfirmed_return_preserves_claims(task):
    task.game.run.return_value = report(fee=6)
    task.game.return_to_world.side_effect = TargetRuntimeError("coffee_return", "未确认返回")
    with pytest.raises(TargetRuntimeError) as exc:
        task.run("自动刷任务", stage=3, times=2)
    summary = exc.value.detail["coffee"]
    assert summary["state"] == "return_unconfirmed" and summary["reason"] == "count_reached"
    assert summary["claims"] == 2 and summary["stamina_spent"] == 12
    assert task.game.run.call_count == 2
    task.game.return_to_world.assert_called_once_with()


def test_red_price_at_zero_balance_returns_insufficient_stamina(monkeypatch, task):
    game = task.game
    monkeypatch.setattr(modes, "sleep", lambda _: None)
    monkeypatch.setattr(cc, "choose_daily", Mock(return_value="理论与实践"))
    game.ui.read.return_value = [
        Mock(text="理论与实践"),
        Mock(text='<img id="Icon_Stamina_IntelCenter"/><_H_Red36_A>20</>'),
    ]
    game.balance.return_value = "0"
    result = modes.CoffeeTask(game).run("自动刷任务", stage=7, times=0)
    assert result["reason"] == "insufficient_stamina" and result["cost"] == 20
    assert result["balance"] == 0 and result["rounds"] == 0
    game.run.assert_not_called()


def test_ten_paid_rounds_never_continue_until_empty(task):
    task.game.prepare_entry.return_value = {"status": "level_select"}
    task.game.balance.return_value = "300"
    task._choose.return_value = 20
    task.game.run.return_value = report(fee=20)
    result = task.run("自动刷任务", stage=7, times=10)
    task.game.prepare_entry.assert_called_once_with()
    task.game.return_to_world.assert_called_once_with()
    assert result["navigation"]["status"] == "level_select"
    assert result["reason"] == "count_reached"
    assert result["rounds"] == result["claims"] == task.game.run.call_count == 10
    assert result["stamina_spent"] == 200
