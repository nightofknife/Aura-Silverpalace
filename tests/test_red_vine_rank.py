"""Read-only action rankings for decision recordings."""
from types import SimpleNamespace

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine import market, policy
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.score import Joker
from tools.red_vine_native import runtime


@pytest.fixture
def actor():
    try:
        market.runtime()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))
    return market.Market()


def test_play_values_are_raw_and_complete(monkeypatch):
    model = policy.Policy()
    s = RoundEnv.from_campaign(Campaign(104)).reset(925)
    moves = policy.candidates(s)
    values = model.values(policy.describe(s, moves))
    ranked = model.rank(s)
    assert len(ranked) == 436
    assert ranked == sorted(zip(moves, values.tolist()), key=lambda pair: -pair[1])
    assert ranked[0][0] == model.select(s)
    assert ranked[0][0].action == model(s)
    assert all(type(q) is float for _, q in ranked)

    monkeypatch.setattr(model, "values", lambda x: np.full(len(x), -2.75))
    assert model.rank(s) == [(m, -2.75) for m in moves]
    assert model.select(s) == moves[0]


@pytest.mark.parametrize("phase", [0, 1, 2])
def test_market_argmax_matches_ranking_without_side_effects(actor, phase):
    c = Campaign(503, jokers=(Joker(1), Joker(2), Joker(34)), eternal=(False, True, False),
                 consumables=(Offer(3, 5), Offer(3, 7)), money=35)
    state = None
    if phase == 2:
        state = RoundEnv.from_campaign(c).reset(102)
    else:
        c.finish_round(c.target, 2, offers=(Offer(1, 23, 1), Offer(1, 54, 4), Offer(2, 3), Offer(3, 4)))
    records = []
    actor.log = records.append
    before = (c.money, c.jokers, c.consumables, c.offers, c.rng.getstate())
    ranked = actor.rank(c, phase, state)
    assert records == []
    assert before == (c.money, c.jokers, c.consumables, c.offers, c.rng.getstate())
    choice = actor._choose(c, phase, state)
    assert ranked[0] == (choice, records[0]["logit"])
    assert len(ranked) == records[0]["options"] == len(set(m for m, _ in ranked))
    assert ranked == sorted(ranked, key=lambda item: -item[1])
    if phase == 2:
        # Two seals, each selecting 1, 2 or 3 out of 10 cards, plus pass.
        assert len(ranked) == 351
    elif phase == 0:
        assert not any(m[0] == market.SELL and m[1] == 1 for m, _ in ranked)


def test_market_ties_and_unscaled_negative_logits(actor):
    c = Campaign(104, jokers=(Joker(1), Joker(2), Joker(3)))
    c.finish_round(c.target, 1)
    actor.weights = np.zeros(market.ACTOR, np.float32)
    actor.weights[1201] = -10
    ranked = actor.rank(c, 1)
    assert [m for m, _ in ranked] == [
        (market.PASS, -1, -1, 0), (market.SWAP, 2, 1, 0),
        (market.SWAP, 1, 0, 0), (market.SWAP, 2, 0, 0),
    ]
    assert [logit for _, logit in ranked] == [0., 0., -3., -3.]
    assert actor._choose(c, 1) == ranked[0][0]


def test_stale_native_library_fails_explicitly(monkeypatch):
    runtime.runtime.cache_clear()
    old = SimpleNamespace(batch=SimpleNamespace(), decide=SimpleNamespace())
    monkeypatch.setattr(runtime, "library", lambda: "obsolete")
    monkeypatch.setattr(runtime.ct, "CDLL", lambda path: old)
    with pytest.raises(RuntimeError, match="market_rank_v1"):
        runtime.runtime()


@pytest.mark.parametrize("level,limit", [(106, 5), (201, 6), (501, 4)])
def test_full_shop_does_not_spend_unowned_slot(actor, level, limit):
    # Same four offers as 10616. Only one of the occupied slots can be sold.
    c = Campaign(level, round_index=16, money=19, jokers=tuple(Joker(i+1) for i in range(limit)),
                 eternal=(False,) + (True,)*(limit-1))
    c.phase = "shop"
    c.offers = (Offer(1,22,1), Offer(1,24,5), Offer(2,8), Offer(3,7))
    moves = {m[:3] for m, _ in actor.rank(c, 0)}
    assert (market.BUY, 1, -1) not in moves
    assert (market.BUY, 0, -1) not in moves
    assert {m for m in moves if m[0] == market.REPLACE} == {
        (market.REPLACE, 0, 0), (market.REPLACE, 1, 0)}
    assert (market.BUY, 2, -1) in moves and (market.BUY, 3, -1) in moves
    c.sell_joker(0)
    assert (market.BUY, 1, -1) in {m[:3] for m, _ in actor.rank(c, 0)}
    c.buy(1)
    assert c.max_jokers == limit+1
    c.buy(0)
    c.offers = (Offer(1, 24, 5), Offer(1, 27, 1), None, None)
    c.money = 30
    options = [m for m, _ in actor.rank(c, 0)]
    assert not any(m[0] == market.BUY for m in options)
    assert {m[2] for m in options if m[0] == market.REPLACE} == {limit}
    c.sell_joker(limit-1)
    assert len(c.jokers) == c.max_jokers == limit
    with pytest.raises(ValueError, match="No informant slot"):
        c.buy(0)
