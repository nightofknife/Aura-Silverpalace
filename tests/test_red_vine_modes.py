"""Offline mode transitions, including explicit purchase reconciliation."""
from contextlib import nullcontext
from unittest.mock import MagicMock, call

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.red_vine import modes


def main(balance=209, passed="101,102,103,104,105", levels="101,102,103,104,105,106", saved=0):
    return f"main|v|{balance}|1|{saved}|1,2|{levels}|{passed}"


def page(phase, balance=209, count=0, cost=0, maximum=0, won=1):
    return f"{phase}|win|{balance}|10520|148648|{won}|{count}|{maximum}|{cost}"


WIN = dict(round_id=10520, score=148648, won=True)
OPEN = "levels|level|209|105|5|0"


@pytest.fixture
def task(monkeypatch):
    game = MagicMock()
    game.live.target.operation.side_effect = nullcontext
    monkeypatch.setattr(modes, "LiveCampaign", lambda target, log: game)
    monkeypatch.setattr(modes, "sleep", lambda _: None)
    obj = modes.RedVineTask(None)
    obj._wait = MagicMock()
    obj._send = MagicMock()
    return obj


def actions(task):
    return [c.args[1:] for c in task._send.call_args_list]


def test_auto_updates_progress_and_skips_reward(task):
    first = "levels|level|209|106|5|0"
    task._wait.side_effect = [main(passed="101,102,103,104"), first, OPEN,
                              page("summary"), page("offer", count=26, cost=130, maximum=26),
                              page("exit"), main(passed=",".join(map(str, modes.ROOMS)))]
    task.game.play.return_value = [WIN]
    result = task.run()
    assert result["reason"] == "all_cleared" and result["stamina_spent"] == 0
    assert result["copies_claimed"] == result["last"]["copies_claimed"] == 0
    assert actions(task) == [("open",), ("tab", 105), ("start", 105), ("continue",), ("skip",), ("exit",)]
    task.game.play.assert_called_once_with(expected_level=105)


@pytest.mark.parametrize("times,balance,reason", [(2, 209, "count_reached"), (0, 10, "insufficient_stamina")])
def test_farm_counts_only_confirmed_claims(task, times, balance, reason):
    pages = [main(balance)]
    for _ in range(2):
        pages.extend([f"levels|level|{balance}|105|5|0", page("summary", balance),
                      page("offer", balance, 2, 10, 2), page("offer", balance, 1, 5, 2),
                      page("exit", balance-5), main(balance-5)])
        balance -= 5
    task._wait.side_effect = pages
    task.game.play.return_value = [WIN]
    result = task.run(modes.FARM, stage=105, times=times)
    assert result["reason"] == reason
    assert result["rounds"] == result["claims"] == 2 and result["stamina_spent"] == 10
    assert result["copies_claimed"] == 2 and result["last"]["copies_claimed"] == 1
    assert actions(task) == [("open",), ("start", 105), ("continue",), ("reduce", 1),
                             ("claim", 1), ("exit",)] * 2


def test_multiple_copies_are_one_confirmed_transaction(task):
    task._wait.side_effect = [main(), OPEN, page("offer", 209, 2, 10, 2),
                              page("exit", 199), main(199)]
    task.game.play.return_value = [WIN]
    result = task.run(modes.FARM, 105, times=1, copies=2)
    assert result["copies_claimed"] == result["last"]["copies_claimed"] == 2
    assert result["claims"] == 1 and result["stamina_spent"] == 10
    task.live.log.assert_called_once_with(dict(event="claim_confirmed", round_id=10520,
                                              copies=2, stamina_before=209,
                                              stamina_after=199, stamina_cost=10))


def test_no_second_claim_on_unknown_debit(task):
    task._wait.side_effect = [page("offer", 209, 2, 10, 2), page("exit", 209)]
    with pytest.raises(TargetRuntimeError):
        task.finish(WIN, 2)
    assert actions(task) == [("claim", 2)]
    task.live.log.assert_not_called()


def test_101_repeat_settlement_verifies_each_reduction_and_current_balance(task):
    # The balance increased while the game was open. Charge against the
    # actual last quote, not the original menu or the summary.
    result = dict(round_id=10106, score=4544, won=True, target=2000)
    task.game.play.return_value = [result]
    task._wait.side_effect = [
        main(), "levels|v|209|106|5|0", "levels|v|209|101|5|0",
        "summary|w|209|10106|4544|1|0|0|0",
        *(f"offer_exit|w|210|10106|4544|1|{n}|4|{5*n}" for n in (4, 3, 2, 1)),
        "exit|w|205|10106|4544|1|0|0|0", main(205),
    ]
    stats = task.run(modes.FARM, 101, times=1, copies=1)
    assert actions(task) == [("open",), ("tab", 101), ("start", 101), ("continue",),
                             ("reduce", 1), ("reduce", 1), ("reduce", 1), ("claim", 1), ("exit",)]
    assert stats["claims"] == stats["copies_claimed"] == 1
    assert stats["stamina_spent"] == 5 and stats["stamina"] == 205
    assert stats["reason"] == "count_reached"
    task.live.log.assert_called_once_with(dict(event="claim_confirmed", round_id=10106,
                                              copies=1, stamina_before=210,
                                              stamina_after=205, stamina_cost=5))


def test_skip_and_exit_accepts_direct_return_without_a_second_click(task):
    task._wait.side_effect = [page("offer_exit", 209, 4, 20, 4), main()]
    menu, paid = task.finish(WIN)
    assert actions(task) == [("skip",)]
    assert paid == 0 and menu.stamina == 209


@pytest.mark.parametrize("bad", [page("offer", 4, 1, 5, 1), page("offer", 209, 2, 5, 2),
                                 page("offer", 209, 27, 135, 26), page("offer", won=0)])
def test_unconfirmed_price_or_result_stops(task, bad):
    task._wait.return_value = bad
    with pytest.raises(TargetRuntimeError):
        task.finish(WIN, 1)
    task._send.assert_not_called()


def test_unexpected_reduction_stops(task):
    task._wait.side_effect = [page("offer", 209, 3, 15, 3), page("offer", 209, 1, 5, 3)]
    with pytest.raises(TargetRuntimeError):
        task.finish(WIN, 1)
    assert actions(task) == [("reduce", 1)]


def test_loss_does_not_claim_or_restart(task):
    task._wait.side_effect = [main(), OPEN, page("offer", 209, 2, 10, 2, won=0),
                              page("exit", won=0), main()]
    task.game.play.return_value = [dict(WIN, won=False)]
    out = task.run(modes.FARM, 105, times=0)
    assert out["reason"] == "lost" and not out["claims"]
    assert actions(task)[-2:] == [("skip",), ("exit",)]


def test_10520_regular_clear_but_failed_final_does_not_pay_or_hang(task):
    loss = dict(round_id=10520, score=120942, target=142500, won=False)
    task._wait.side_effect = [
        main(212), "levels|v|212|105|5|0",
        "summary|w|212|10520|120942|1|0|0|0",
        "offer_exit|w|212|10520|120942|1|4|4|20", main(212)]
    task.game.play.return_value = [loss]
    out = task.run(modes.FARM, 105, times=0)
    assert actions(task) == [("open",), ("start", 105), ("continue",), ("skip",)]
    assert out["reason"] == "lost" and out["claims"] == out["stamina_spent"] == 0


@pytest.mark.parametrize("rid,target", [(10512,16000), (10520,999999), (10521,150000)])
def test_mismatched_summary_is_not_a_regular_clear(task, rid, target):
    task._wait.return_value = f"summary|w|212|{rid}|1000|1|0|0|0"
    with pytest.raises(TargetRuntimeError):
        task.finish(dict(round_id=rid, score=1000, target=target, won=False), 1)
    task._send.assert_not_called()


@pytest.mark.parametrize("menu,reason", [(main(saved=1), "unfinished"), (main(4), "insufficient_stamina"),
                                         (main(levels="101"), "locked")])
def test_unavailable(task, menu, reason):
    task._wait.return_value = menu
    assert task.run(modes.FARM, 105)["reason"] == reason
    task._send.assert_not_called()


def test_price_changed_before_start(task):
    task._wait.side_effect = [main(), "levels|level|209|105|6|0", main()]
    assert task.run(modes.FARM, 105)["reason"] == "cost_changed"
    assert actions(task) == [("open",), ("back",)]


@pytest.mark.parametrize("kw", [{"mode": "领取"}, {"copies": 0}, {"times": True}, {"stage": 109}])
def test_invalid_parameters(task, kw):
    with pytest.raises(TargetRuntimeError):
        task.run(**kw)
    task._wait.assert_not_called()


def test_readiness_can_poll_but_never_resends(task):
    from plans.silver_city.src.services.red_vine.live import Live
    task.live._ready = Live._ready.__get__(task.live)
    task.live._request.side_effect = ["wait/disabled", "ready", TimeoutError()]
    with pytest.raises(TimeoutError):
        modes.RedVineTask._send(task, OPEN, "start", 105)
    check = modes.query.ready(OPEN, "start", 105)
    assert "Broadcast" not in check
    assert task.live._request.call_args_list == [
        call(check), call(check), call(modes.query.click(OPEN, "start", 105), write=True)]
