"""Offline mode transitions, including explicit purchase reconciliation."""
from contextlib import nullcontext
import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest
import yaml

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
    obj.return_to_world = MagicMock()
    return obj


def actions(task):
    return [c.args[1:] for c in task._send.call_args_list]


def test_open_reconciles_only_exact_difficulty_without_another_click(task):
    task._send.side_effect = modes.MissingClickReceipt()
    task._wait.return_value = OPEN
    assert task._select(modes.Menu.read(main()),105)==OPEN
    assert actions(task)==[("open",)]
    task._wait.assert_called_once_with({"levels"}, timeout=8)


@pytest.mark.parametrize("actual", [
    "levels|level|209|104|5|0", "levels|level|209|105|5|1", "levels|level|204|105|5|0"
])
def test_uncertain_open_cannot_switch_levels_or_spend(task,actual):
    task._send.side_effect = modes.MissingClickReceipt()
    task._wait.return_value = actual
    with pytest.raises(modes.MissingClickReceipt):
        task._select(modes.Menu.read(main()),105)
    assert actions(task)==[("open",)]


def test_action_preflights_and_keeps_cli_output_clean(monkeypatch, tmp_path, capsys):
    from plans.silver_city.src.actions import red_vine_actions as entry
    deps = MagicMock()
    deps.config.provider = "bridge"
    deps.session.root = tmp_path
    monkeypatch.setattr(entry, "resolve_runtime_config", lambda _: deps.config)
    monkeypatch.setattr(entry, "get_log_session", lambda: deps.session)
    monkeypatch.setattr(entry, "runtime", deps.runtime)
    monkeypatch.setattr(entry, "SilverCityWindow", deps.window)
    monkeypatch.setattr(entry, "RedVineTask", deps.task)
    deps.runtime.side_effect = FileNotFoundError("compiler")
    with pytest.raises(FileNotFoundError):
        entry.red_vine(None)
    deps.window.create.assert_not_called()
    deps.runtime.side_effect = None
    deps.task.return_value.run.return_value = {"reason": "completed"}
    result = entry.red_vine(None, mode=modes.SINGLE)
    deps.task.return_value.run.assert_called_once_with(modes.SINGLE, 101, 1, 1, auto_retry=False)
    assert capsys.readouterr().out == ""
    rows = Path(result["log_path"]).read_text(encoding="utf8").splitlines()
    assert [json.loads(r)["event"] for r in rows] == ["start", "stop"]
    result = entry.red_vine(None, mode=modes.SINGLE, stage=105, auto_retry=True)
    deps.task.return_value.run.assert_called_with(modes.SINGLE, 105, 1, 1, auto_retry=True)
    assert json.loads(Path(result["log_path"]).read_text(encoding="utf8").splitlines()[0])["auto_retry"]


@pytest.mark.parametrize("provided,expected", [({}, False), ({"auto_retry": True}, True),
                                                ({"auto_retry": "false"}, False)])
def test_auto_retry_input_renders_as_boolean(provided, expected):
    from packages.aura_core.config.template import TemplateRenderer
    from packages.aura_core.scheduler.validation import InputValidator
    plan = Path(__file__).resolve().parents[1] / "plans" / "silver_city"
    task = yaml.safe_load((plan / "tasks/red_vine.yaml").read_text(encoding="utf8"))
    ok, inputs = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], provided)
    assert ok, inputs
    params = asyncio.run(TemplateRenderer(None, None).render(
        task["steps"]["play"]["params"], {"inputs": inputs}))
    assert params["auto_retry"] is expected
    manifest = yaml.safe_load((plan / "manifest.yaml").read_text(encoding="utf8"))
    action = next(a for a in manifest["exports"]["actions"] if a["name"] == "red_vine")
    field = next(f for f in action["parameters"] if f["name"] == "auto_retry")
    assert not field["required"] and field["default"] is False


def test_resume_only_existing_save(task):
    page = "levels|level|244|106|5|1"
    task._wait.side_effect = [main(saved=1), page]
    task.resume_saved()
    assert actions(task) == [("open_saved",), ("resume", 106)]
    task.game.play.assert_called_once_with(expected_level=106, continuing=True)


@pytest.mark.parametrize("stamp", [main(), OPEN, "levels|level|244|109|5|1"])
def test_resume_does_not_start_new_game(task, stamp):
    task._wait.return_value = stamp
    with pytest.raises(TargetRuntimeError):
        task.resume_saved()
    task._send.assert_not_called()
    task.game.play.assert_not_called()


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


def test_single_replays_one_cleared_stage_without_spending(task):
    task._wait.side_effect = [main(0), "levels|level|0|105|5|0",
                              page("offer_exit", 0, 4, 20, 4), main(0)]
    task.game.play.return_value = [WIN]
    result = task.run(modes.SINGLE, stage=105, times=0, copies=4)
    assert result["reason"] == "completed" and result["rounds"] == 1
    assert result["stamina_spent"] == result["claims"] == result["copies_claimed"] == 0
    assert actions(task) == [("open",), ("start", 105), ("skip",)]
    task.game.play.assert_called_once_with(expected_level=105)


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
    assert not out["auto_retry"] and out["retries"] == 0
    assert actions(task)[-2:] == [("skip",), ("exit",)]


END_LOSS = dict(round_id=10520, score=120942, target=142500, won=False)
REGULAR_OFFER = "offer_exit|w|209|10520|120942|1|4|4|20"


def test_retry_stays_on_same_level_after_a_regular_clear(task):
    # An ordinary victory marks 105 passed and unlocks 106. Retry 105 first,
    # even though the list of unpassed levels now starts at 106.
    task._wait.side_effect = [
        main(passed="101,102,103,104"), OPEN,
        "summary|w|209|10520|120942|1|0|0|0", REGULAR_OFFER,
        main(), OPEN, page("offer_exit", count=2, maximum=2, cost=10),
        main(passed=",".join(map(str, modes.ROOMS))),
    ]
    task.game.play.side_effect = [[END_LOSS], [WIN]]
    out = task.run(auto_retry=True)
    assert task.game.play.call_args_list == [call(expected_level=105)] * 2
    assert out["reason"] == "all_cleared" and out["last"]["full_clear"]
    assert (out["rounds"], out["retries"], out["stamina_spent"]) == (2, 1, 0)
    assert actions(task) == [("open",), ("start", 105), ("continue",), ("skip",),
                             ("open",), ("start", 105), ("skip",)]
    task.live.log.assert_called_once_with(dict(event="retry", level=105, retries=1, previous_round=10520))


def test_single_auto_retry_before_final_and_without_end_stage(task):
    opening = "levels|v|0|101|5|0"
    failure = dict(round_id=10104, score=900, target=1000, won=False)
    win = dict(round_id=10106, score=2000, target=2000, won=True)
    task.game.play.side_effect = [[failure], [failure], [win]]
    task._wait.side_effect = [
        main(0), opening, "exit|w|0|10104|900|0|0|0|0",
        main(0), opening, "exit|w|0|10104|900|0|0|0|0",
        main(0), opening, "exit|w|0|10106|2000|1|0|0|0", main(0),
    ]
    stats = task.run(modes.SINGLE, 101, times=5, auto_retry=True)
    assert stats["reason"] == "completed"
    assert (stats["rounds"], stats["retries"], stats["claims"]) == (3, 2, 0)
    assert stats["last"]["score"] == 2000 and stats["last"]["full_clear"]
    assert actions(task).count(("start", 101)) == 3


def test_retry_farm_skips_incomplete_win_and_counts_only_full_claims(task):
    partial = dict(round_id=10512, score=18000, target=16000, won=True)
    task.game.play.side_effect = [[partial], [END_LOSS], [WIN], [WIN]]
    task._wait.side_effect = [
        main(), OPEN, "offer_exit|w|209|10512|18000|1|2|2|10", main(),
        OPEN, REGULAR_OFFER, main(),
        OPEN, page("offer", 209, 2, 10, 2), page("exit", 199), main(199),
        "levels|v|199|105|5|0", page("offer", 199, 2, 10, 2), page("exit", 189), main(189),
    ]
    out = task.run(modes.FARM, 105, times=2, copies=2, auto_retry=True)
    assert out["reason"] == "count_reached"
    assert (out["rounds"], out["retries"], out["claims"]) == (4, 2, 2)
    assert out["copies_claimed"] == 4 and out["stamina_spent"] == 20
    assert [a for a in actions(task) if a[0] in ("skip", "claim")] == [
        ("skip",), ("skip",), ("claim", 2), ("claim", 2)]


@pytest.mark.parametrize("next_menu,reason", [(main(saved=1), "unfinished"),
                                               (main(levels="101"), "locked"),
                                               (main(4), "insufficient_stamina")])
def test_retry_observes_returned_menu_before_starting(task, next_menu, reason):
    task.game.play.return_value = [END_LOSS]
    task._wait.side_effect = [main(), OPEN, REGULAR_OFFER, next_menu]
    out = task.run(modes.FARM, 105, times=0, auto_retry=True)
    assert out["reason"] == reason and out["retries"] == 0 and out["rounds"] == 1
    assert actions(task) == [("open",), ("start", 105), ("skip",)]


def test_retry_does_not_catch_ui_exceptions_or_replay_unknown_calls(task):
    task.game.play.return_value = [END_LOSS]
    task._wait.side_effect = [main(), OPEN, REGULAR_OFFER, TimeoutError("missing skip receipt")]
    with pytest.raises(TimeoutError):
        task.run(modes.SINGLE, 105, auto_retry=True)
    assert actions(task) == [("open",), ("start", 105), ("skip",)]


@pytest.mark.parametrize("last", [dict(END_LOSS, round_id=10420), dict(END_LOSS, target=1)])
def test_retry_will_not_restart_on_an_unrelated_result(task, last):
    task.game.play.return_value = [last]
    task._wait.side_effect = [main(), OPEN]
    with pytest.raises(TargetRuntimeError):
        task.run(modes.SINGLE, 105, auto_retry=True)
    assert actions(task) == [("open",), ("start", 105)]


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


@pytest.mark.parametrize("kw", [{"mode": "领取"}, {"copies": 0}, {"times": True}, {"stage": 109},
                                {"auto_retry": 1}, {"auto_retry": "false"}])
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
    check = modes.wire.nav(OPEN, "start", 105, check=True)
    assert check.op == "check_nav_start"
    assert task.live._request.call_args_list == [
        call(check), call(check), call(modes.wire.nav(OPEN, "start", 105), write=True)]


def test_travel_and_exit_once_for_all_retries(monkeypatch, task):
    trip = MagicMock()
    trip.enter.return_value = {"point_id": 109005, "steps": 2}
    factory = MagicMock(return_value=trip)
    monkeypatch.setattr(modes.world, "RedVineTrip", factory)
    task._wait.side_effect = [
        modes.world.WORLD_PAGE, main(), OPEN, REGULAR_OFFER, main(), OPEN,
        page("offer_exit", count=3, maximum=3, cost=15), main(),
    ]
    task.game.play.side_effect = [[END_LOSS], [WIN]]
    result = task.run(modes.SINGLE, 105, auto_retry=True)
    assert result["state"] == "world" and result["retries"] == 1 and result["rounds"] == 2
    assert result["navigation"]["point_id"] == 109005 and result["claims"] == 0
    assert task.game.play.call_args_list == [call(expected_level=105)] * 2
    factory.assert_called_once_with(task.live)
    trip.enter.assert_called_once_with()
    task.return_to_world.assert_called_once_with(modes.Menu.read(main()))


def test_menu_start_skips_travel_and_parent_can_own_exit(monkeypatch, task):
    trip = MagicMock()
    monkeypatch.setattr(modes.world, "RedVineTrip", trip)
    task.game.play.return_value = [WIN]
    task._wait.side_effect = [main(), OPEN, page("offer_exit", count=1, cost=5, maximum=1), main()]
    out = task.run(modes.SINGLE, 105)
    assert "navigation" not in out and out["state"] == "world"
    task.return_to_world.assert_called_once()
    task.return_to_world.reset_mock()
    task._wait.reset_mock()
    task._wait.side_effect = [main(), OPEN, page("offer", count=1, cost=5, maximum=1),
                              page("exit", 204), main(204)]
    out = task.run(modes.FARM, 105, activity_only=True)
    assert out["state"] == "activity" and out["stamina_spent"] == 5
    assert modes.world.WORLD_PAGE not in task._wait.call_args_list[0].args[0]
    task.return_to_world.assert_not_called()
    trip.assert_not_called()


def test_preexisting_save_is_not_overwritten_on_world_entry(monkeypatch, task):
    trip = MagicMock()
    trip.enter.return_value = {"steps": 2}
    monkeypatch.setattr(modes.world, "RedVineTrip", lambda _: trip)
    task._wait.side_effect = [modes.world.WORLD_PAGE, main(saved=1)]
    out = task.run(modes.CLEAR, auto_retry=True)
    assert out["reason"] == "unfinished" and out["state"] == "world"
    task._send.assert_not_called()
    task.game.play.assert_not_called()
    task.return_to_world.assert_called_once_with(modes.Menu.read(main(saved=1)))


def test_world_resume_never_starts_a_new_level(monkeypatch, task):
    trip = MagicMock()
    trip.enter.return_value = {"steps": 2}
    monkeypatch.setattr(modes.world, "RedVineTrip", lambda _: trip)
    task._wait.side_effect = [modes.world.WORLD_PAGE, main(saved=1), "levels|v|209|105|5|1"]
    task.resume_saved()
    assert actions(task) == [("open_saved",), ("resume", 105)]
    task.game.play.assert_called_once_with(expected_level=105, continuing=True)


def test_ambiguous_interaction_never_taps_or_starts_twice(monkeypatch, task):
    trip = MagicMock()
    trip.enter.return_value = {"steps": 2}
    monkeypatch.setattr(modes.world, "RedVineTrip", lambda _: trip)
    task._wait.side_effect = [modes.world.WORLD_PAGE, TargetRuntimeError("timeout", "未看到红藤")]
    with pytest.raises(TargetRuntimeError):
        task.run(modes.SINGLE, 105, auto_retry=True)
    trip.enter.assert_called_once()
    task._send.assert_not_called()
    task.return_to_world.assert_not_called()


def test_failed_world_exit_preserves_confirmed_fees_and_does_not_restart(task):
    task._wait.side_effect = [main(), OPEN, page("offer", count=1, cost=5, maximum=1),
                              page("exit", 204), main(204)]
    task.game.play.return_value = [WIN]
    task.return_to_world.side_effect = TargetRuntimeError("red_vine_return", "未确认返回")
    with pytest.raises(TargetRuntimeError) as caught:
        task.run(modes.FARM, 105, auto_retry=True)
    result = caught.value.detail["red_vine"]
    assert result["state"] == "return_unconfirmed" and result["claims"] == 1 and result["stamina_spent"] == 5
    assert actions(task).count(("claim", 1)) == 1
    task.return_to_world.assert_called_once()
