"""Simulated ledgers and menus only. No host process or live target."""
from unittest.mock import MagicMock, Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import coffee_controls, coffee_modes
from plans.silver_city.src.services.auto_play import activities
from plans.silver_city.src.services.red_vine import modes
from test_red_vine_modes import OPEN, WIN, main, page
from test_silver_coffee import price_text, run, view, widget  # noqa: F401
from test_silver_daily_rewards import _DISPATCH_SCENE, estates, game  # noqa: F401


@pytest.fixture
def ledger(estates):
    estates.lua.execute("function _SP.ModuleManager.CurrentModule.SubModules.IntelCenter:GetCurrentStamina() "
                        "return 37 end")
    reader = MagicMock(uid="123", target=estates.task.target)
    reader.request.side_effect = estates.lua.execute
    events = []
    service = activities.Activities(reader, before=lambda row: events.append(("quote", row)),
                                    confirmed=lambda row: events.append(("confirmed", row)))
    return service, events


def test_read_only_status_and_daily_counters(ledger, estates):
    service, events = ledger
    value = service.status()
    assert (value["coins"], value["securities"], value["stamina"]) == (932912, 100, 37)
    assert value["income"] and value["pending_securities"] == 810
    assert value["daily"] and value["daily_points"] == 20
    assert value["daily_claimed"] == [1] and value["daily_tiers"] == []
    assert value["houses"][4]["currency"] == 17 and value["houses"][3]["state"] == "locked"
    assert value["battle_pass"] and not value["dispatch_known"]
    estates.lua.execute(_DISPATCH_SCENE + """
    _SP.ModuleManager.CurrentModule.SubModules.BigMonthCard.SubSystems.Data.BigMonthCardInfo={}
    house.LastClaimTime=os.time()
    """)
    value = service.status()
    assert value["dispatch"] and value["dispatch_known"] and value["battle_pass"] is None
    assert not value["income"] and value["income_cooldown"] > 0
    assert not events and not estates.writes and not estates.keys.press_key.called


def test_prewrite_each_purchase_and_collect_newly_unlocked_houses(ledger, estates):
    service, events = ledger
    service.rewards({"property_income": ["buy_property"]})
    assert [(kind, row["id"], row["balance"]) for kind, row in events] == [
        ("quote", 2, 100), ("confirmed", 2, 50),
        ("quote", 3, 50), ("confirmed", 3, 30),
        ("quote", 4, 932912), ("confirmed", 4, 132912),
    ]
    for (_, before), (_, after) in zip(events[::2], events[1::2]):
        assert before["action"] == after["action"] == "buy_property"
        assert before["currency"] == after["currency"]
        assert before["price"] == after["price"] == before["balance"] - after["balance"]
    service.rewards({"property_income": ["buy_property"]})
    assert len(events) == 6 and estates.lua.globals().payments == 3
    assert estates.lua.globals().income == 810


def test_missing_or_failed_purchase_journal_never_submits(ledger, estates):
    service, events = ledger
    service.before = Mock(side_effect=OSError("journal unavailable"))
    with pytest.raises(OSError):
        service.rewards({"property_income": ["buy_property"]})
    assert not events and estates.lua.globals().payments == 0


def test_inexact_ownership_never_receipted(ledger, estates):
    service, events = ledger
    estates.lua.execute("noOwnership=true")
    with pytest.raises(TargetRuntimeError):
        service.rewards({"property_income": ["buy_property"]})
    assert [kind for kind, _ in events] == ["quote"]
    assert estates.lua.globals().payments == 1


def test_rewards_without_implicit_purchase(ledger, estates):
    service, events = ledger
    service.rewards({"property_income": ["income"], "daily": ["mission", "tier"]})
    value = service.status()
    assert not events and estates.lua.globals().payments == 0
    assert not value["income"] and not value["daily"]
    assert value["daily_claimed"] == [1, 3, 6] and value["daily_tiers"] == [20, 40, 60]


@pytest.mark.parametrize("steps", [{}, {"daily": ["buy_property"]}, {"property_income": ["income", "income"]}])
def test_reject_malformed_steps_before_query(steps):
    reader = MagicMock()
    with pytest.raises(ValueError):
        activities.Activities(reader, before=Mock(), confirmed=Mock()).rewards(steps)
    assert not reader.mock_calls


@pytest.fixture
def arcade(monkeypatch):
    monkeypatch.setattr(activities, "wait_world_motion", Mock())
    gateway = MagicMock()
    gateway.balance.return_value = (1000, 209)
    gateway.enter.return_value = "ready"
    monkeypatch.setattr(activities, "Arcade", lambda reader: gateway)
    monkeypatch.setattr("tools.red_vine_native.runtime.runtime", Mock())
    service = activities.Activities(MagicMock(), before=Mock(), confirmed=Mock())
    return service, gateway


def test_reopen_only_stale_observation_after_coffee(monkeypatch):
    from test_silver_dungeon_navigation import frame
    reader = MagicMock(pid=17)
    host = MagicMock()
    sampler = MagicMock()
    sampler.stream.side_effect = [[dict(sample={"error": "changed"})], [frame()]*5]
    monkeypatch.setattr(activities, "PublicHost", host)
    monkeypatch.setattr(activities, "_host_pid", lambda: 18)
    monkeypatch.setattr(activities, "_StandReader", Mock())
    monkeypatch.setattr(activities, "_StandSampler", lambda _: sampler)
    monkeypatch.setattr(activities, "sleep", lambda _: None)
    activities.wait_world_motion(reader)
    assert host.call_count == 2
    assert all(c.args == (17,18) for c in host.call_args_list)
    assert reader.verify.call_count == 3


@pytest.mark.parametrize("args", [
    ("coffee", 0, 4), ("coffee", 1, 4, 2), ("coffee", 1, 0), ("coffee", True, 4),
    ("red_vine", 101, 5, 2), ("red_vine", 999, 5), ("red_vine", 101, 5, True), ("unknown", 1, 4),
])
def test_invalid_ride_no_entry(arcade, args):
    service, gateway = arcade
    with pytest.raises(ValueError):
        service.play(*args)
    assert not gateway.mock_calls


def test_no_ride_on_insufficient_or_locked(arcade):
    service, gateway = arcade
    gateway.balance.return_value = (100, 5)
    assert service.play("coffee", 3, 6)["reason"] == "insufficient_stamina"
    gateway.enter.assert_not_called()
    gateway.enter.return_value = "locked"
    assert service.play("coffee", 1, 4)["unlocked"] == []
    gateway.leave.assert_not_called()
    service.confirmed.assert_not_called()


@pytest.mark.parametrize("cost,passed,reason", [(4, True, "count_reached"), (4, False, "lost"),
                                               (6, True, "cost_changed")])
def test_single_coffee_round_and_reprice(arcade, monkeypatch, cost, passed, reason):
    service, gateway = arcade
    workshop = MagicMock()
    workshop.ui.send.side_effect = ["111/000/locked/locked/locked/locked/locked", "10",
                                    "111/000/000/locked/locked/locked/locked"]
    monkeypatch.setattr(coffee_modes.CoffeeTask, "_choose", Mock(return_value=cost))

    def create(target, before_claim, on_claim):
        def play(**kwargs):
            if passed:
                before_claim()
                on_claim(cost)
            return dict(passed=passed, claimed=passed, stamina_cost=cost if passed else 0)
        workshop.run.side_effect = play
        return workshop
    monkeypatch.setattr(activities, "Workshop", create)
    out = service.play("coffee", 1, 4)
    assert out["reason"] == reason and out["prices"] == {1: cost}
    assert out["unlocked"] == ([1, 2, 3] if cost == 4 and passed else [1, 2])
    assert workshop.run.call_count == int(cost == 4)
    assert service.confirmed.call_count == out["claims"] == int(cost == 4 and passed)
    workshop.prepare_entry.assert_not_called()
    gateway.leave.assert_called_once_with()


def test_coffee_verified_debit_survives_exit_error(run, monkeypatch):
    receipt = run.on_claim = Mock()
    result = view(coffee_controls.RESULT)
    run.ui.panels.return_value = [result]
    run.ui.read.side_effect = [[widget("跳过并退出"), widget("领取奖励"), None, price_text(4)],
                               [widget("退出"), None, None, None]]
    run.ui.send.side_effect = ["101", "97"]
    monkeypatch.setattr(coffee_controls, "claim_reward", Mock(return_value="dispatched"))
    monkeypatch.setattr(run, "_return_to_menu", Mock(side_effect=TargetRuntimeError("exit", "退出失败")))
    with pytest.raises(TargetRuntimeError):
        run.settle(result, dict(mode="daily", passed=True), "领取", expected_cost=4)
    receipt.assert_called_once_with(4)


@pytest.fixture
def vine(monkeypatch):
    host = MagicMock()
    host.play.return_value = [WIN]
    monkeypatch.setattr(modes, "LiveCampaign", lambda *args: host)
    wait, send = MagicMock(), MagicMock()
    monkeypatch.setattr(modes.RedVineTask, "_wait", wait)
    monkeypatch.setattr(modes.RedVineTask, "_send", send)
    return wait, send, host


@pytest.mark.parametrize("failed_exit", [True, False])
def test_red_vine_counts_once_per_claim_even_if_exit_fails(arcade, vine, failed_exit):
    service, gateway = arcade
    wait, send, host = vine
    wait.side_effect = [main(), OPEN, page("offer", 209, 2, 10, 2), page("exit", 199), main(199)]
    if failed_exit:
        gateway.leave.side_effect = ValueError("world")
        with pytest.raises(ValueError, match="world"):
            service.play("red_vine", 105, 10, 2)
    else:
        result = service.play("red_vine", 105, 10, 2)
        assert result["stamina_spent"] == 10 and result["claims"] == 1 and result["red_copies"] == 2
        assert 105 in result["unlocked"]
    service.confirmed.assert_called_once_with(dict(action="red_vine", stamina_spent=10, copies=2))
    assert [c.args[1] for c in send.call_args_list] == ["open", "start", "claim", "exit"]
    host.play.assert_called_once_with(expected_level=105)


def test_smaller_offer_declined_and_replanned(arcade, vine):
    service, gateway = arcade
    wait, send, _ = vine
    wait.side_effect = [main(), OPEN, page("offer_exit", 209, 1, 5, 1), main()]
    result = service.play("red_vine", 105, 10, 2)
    assert result["reason"] == "reward_unavailable" and result["red_copies"] == 1
    assert [c.args[1] for c in send.call_args_list] == ["open", "start", "skip"]
    service.confirmed.assert_not_called()
    gateway.leave.assert_called_once_with()


def test_red_vine_save_handled_without_start(arcade, vine):
    service, gateway = arcade
    wait, send, host = vine
    wait.side_effect = [main(saved=1)]
    assert service.play("red_vine", 105, 5)["reason"] == "unfinished"
    host.play.assert_not_called()
    send.assert_not_called()
    gateway.leave.assert_called_once_with()


def test_red_vine_unknown_debit_no_cleanup_no_retry(arcade, vine):
    service, gateway = arcade
    wait, send, _ = vine
    wait.side_effect = [main(), OPEN, page("offer", 209, 1, 5, 1), page("exit", 209)]
    with pytest.raises(TargetRuntimeError):
        service.play("red_vine", 105, 5)
    assert [c.args[1] for c in send.call_args_list] == ["open", "start", "claim"]
    gateway.leave.assert_not_called()
    service.confirmed.assert_not_called()


def test_red_vine_changed_account_after_round_stops_before_payment(arcade, vine):
    service, gateway = arcade
    wait, send, _ = vine
    wait.side_effect = [main(), OPEN, page("offer", 209, 1, 5, 1)]
    gateway.balance.side_effect = [(1000, 209), ValueError("account")]
    with pytest.raises(ValueError, match="account"):
        service.play("red_vine", 105, 5)
    assert [c.args[1] for c in send.call_args_list] == ["open", "start"]
    gateway.leave.assert_not_called()
    service.confirmed.assert_not_called()
