"""Offline campaign routing. The final score and any loss must stop input."""
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock, call

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.red_vine import live_campaign as campaign


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setattr(campaign, "LiveMarket", Mock())
    target = MagicMock()
    target.operation.side_effect = nullcontext
    client = campaign.LiveCampaign(target, Mock())
    client.live.session = Mock(side_effect=nullcontext)
    client.live._click = Mock()
    client.live._wait = Mock()
    client.live.play_round = Mock()
    return client


def test_gateway_selects_only_red_vine_end(runner):
    stamp = "gateway|panel|10512|23800|16"
    runner.live._wait.side_effect = [stamp, "shop|shop|10513|23800|16"]
    runner.advance(dict(round_id=10512, score=23800, won=True))
    runner.live._click.assert_called_once_with(stamp, "nightmare")


@pytest.mark.parametrize("rid,score", [(10513, 23800), (10512, 23801)])
def test_gateway_rejects_different_result(runner, rid, score):
    runner.live._wait.return_value = f"gateway|panel|{rid}|{score}|16"
    with pytest.raises(TargetRuntimeError):
        runner.advance(dict(round_id=10512, score=23800, won=True))
    runner.live._click.assert_not_called()


def test_regular_win_then_final_score(runner):
    first = "shop|shop|10519|90000|22"
    victory = "victory|panel|10520|140000|20"
    last = "shop|shop|10520|140000|20"
    runner.live._wait.side_effect = [first, victory, last]
    results = [dict(round_id=10519, score=140000, won=True),
               dict(round_id=10520, score=250000, won=True)]
    runner.live.play_round.side_effect = results
    assert runner.play() == results
    runner.live._click.assert_called_once_with(victory, "continue")
    assert runner.live._wait.call_count == 3
    assert runner.live.play_round.call_args_list == [
        call(runner.market.decide, initial_stamp=stamp, before_shop=runner.market.shop,
             before_hand=runner.market.before_hand, return_on_win=True)
        for stamp in [first, last]]


def test_only_resume_accepts_midgame_and_still_checks_level(runner):
    runner.live._wait.return_value = "shop|shop|10616|0|19"
    with pytest.raises(TargetRuntimeError):
        runner.play(expected_level=106)
    with pytest.raises(TargetRuntimeError):
        runner.play(expected_level=105, continuing=True)
    runner.live.play_round.assert_not_called()
    loss = dict(round_id=10616, score=1, won=False)
    runner.live.play_round.return_value = loss
    assert runner.play(expected_level=106, continuing=True) == [loss]


def test_loss_stops_before_any_transition(runner):
    runner.live._wait.return_value = "opponent|panel|10512|19220|9|16000"
    loss = dict(round_id=10512, score=15999, won=False)
    runner.live.play_round.return_value = loss
    assert runner.play() == [loss]
    runner.live._click.assert_not_called()
