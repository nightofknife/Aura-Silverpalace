"""Independent Python campaign transitions driven by the native market actor."""
from hashlib import sha256

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine import market
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.score import Card, Joker


def checkpoint(tmp_path, overrides=None):
    fields = dict(version=market.VERSION, algorithm="reinforce",
                  play_sha256=sha256(market.PLAY_MODEL.read_bytes()).hexdigest(),
                  weights=np.zeros(market.SIZE, np.float32))
    path = tmp_path / "market.npz"
    np.savez(path, **{**fields, **(overrides or {})})
    return path


@pytest.fixture
def actor(tmp_path):
    try:
        market.runtime()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))
    return market.Market(checkpoint(tmp_path))


def shop(**kw):
    c = Campaign(**kw)
    offers = (Offer(1, 23, 1), Offer(1, 1, 1), Offer(2, 3), Offer(3, 6))
    c.finish_round(c.target, 1, discards_left=1, offers=offers)
    return c


@pytest.mark.parametrize("bad", [
    {"version": -1}, {"algorithm": "other"}, {"play_sha256": "wrong"},
    {"weights": np.ones(2047)}, {"weights": np.full(2304, np.nan)},
    {"weights": np.ones((1024, 2))},
])
def test_reject_incompatible_checkpoint(tmp_path, bad):
    with pytest.raises(ValueError):
        market.Market(checkpoint(tmp_path, bad))


def test_tie_is_pass_and_actor_only(actor):
    c = shop(jokers=(Joker(2), Joker(1)))
    old = c.money, c.offers, c.jokers
    assert actor.weights.size == 2048
    assert actor.build(c) == []
    assert c.phase == "shop" and (c.money, c.offers, c.jokers) == old


def test_buy_swap_with_eternal_tag(actor):
    c = shop(jokers=(Joker(2),), eternal=(True,))
    actor.weights[200 + 23] = 1
    actor.weights[1200 + 2] = 1
    assert actor.build(c) == ["buy", "swap"]
    assert [j.id for j in c.jokers] == [23, 2]
    assert c.eternal == (False, True)
    assert c.offers[0] is None


def test_replace_respects_eternal_mask(actor):
    c = shop(jokers=tuple(Joker(n) for n in range(1, 6)), eternal=(True, True, False, True, True))
    actor.weights[200 + 23] = 1
    assert actor.build(c) == ["replace"]
    assert [j.id for j in c.jokers] == [1, 2, 4, 5, 23]
    assert c.eternal == (True, True, True, True, False)


def test_sell_and_refresh(actor):
    c = shop(jokers=(Joker(45),), consumables=(Offer(3, 2),))
    actor.weights[200 + 45] = actor.weights[200 + 81 + 2] = -1
    assert actor.build(c) == ["sell", "sell_seal"]
    assert not c.jokers and not c.consumables
    actor.weights[:] = 0
    actor.weights[32] = 1
    actions = actor.build(c)
    assert actions and set(actions) == {"refresh"}
    assert c.money < c.refresh_cost


@pytest.mark.parametrize("sku", range(1, 19))
def test_use_every_seal(actor, sku):
    c = Campaign(consumables=(Offer(3, sku),), jokers=(Joker(16),))
    env = RoundEnv.from_campaign(c)
    before = env.reset(42)
    actor.weights[1500 + sku] = 1
    actor.weights[1580 + sku] = 1
    s = actor.use_seals(c, env)
    assert not c.consumables and s is env.state
    assert tuple(env.cards[i] for i in env.held) == s.hand
    assert c.deck == env.deck
    assert c.jokers == s.jokers and s.jokers[0].factor == pytest.approx(1.1)
    assert c.money == s.money == before.money * (2 if sku == 4 else 1)
    assert len(env.deck) == 52 + (sku == 16) - 2*(sku == 18)
    assert s.deck_count == before.deck_count - 2*(sku == 18)
    if sku == 16:
        assert c.deck[-1] == before.hand[0] and len(env.cards)-1 not in env.pile
    if sku == 9:
        assert dict(s.deck_counts)[8] == 1
    if sku in (1, 2):
        assert dict(s.deck_counts)[sku] == 2


def test_remove_then_modify_same_display_index_with_duplicates(actor):
    # Duplicate faces are distinct cards, even when the deck already has holes.
    deck = (Card(12, 4),) * 12
    c = Campaign(deck=deck, jokers=(Joker(65), Joker(66)),
                 consumables=(Offer(3, 18), Offer(3, 9)))
    env = RoundEnv.from_campaign(c)
    env.reset(12)
    env.cards[env.pile.pop()] = None
    env._draw()
    first, second = env.held[:2]
    actor.weights[1518], actor.weights[1509] = 2, 1
    s = actor.use_seals(c, env)
    assert len(c.deck) == len(env.deck) == 10
    assert env.cards[first] is None and env.cards[second].buff == 8
    assert dict(s.deck_counts) == {0: 9, 8: 1}
    assert s.jokers[0].chips == 20 and s.jokers[1].factor == pytest.approx(1.3)


def test_transform_reorders_hand_before_second_target(actor):
    c = Campaign(deck=tuple(Card(7, i) for i in range(1, 5)),
                 consumables=(Offer(3, 6), Offer(3, 3)))
    env = RoundEnv.from_campaign(c)
    env.reset(31)
    actor.weights[1506], actor.weights[1503] = 2, 1
    s = actor.use_seals(c, env)
    assert c.deck[0].suit == 4 and c.deck[1].buff == 3
    assert s.hand[0].suit == 2 and s.hand[0].buff == 3
    assert s.hand == tuple(env.cards[i] for i in env.held)
