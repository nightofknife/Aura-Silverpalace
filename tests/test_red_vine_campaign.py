"""Campaign data, transitions and shop policy without a game connection."""
from collections import Counter

import pytest

from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer, ROOMS
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.score import Card, Joker
from plans.silver_city.src.services.red_vine.market import Market


OBSERVED = (Offer(3, 7), Offer(1, 33, 1), Offer(2, 7), Offer(3, 17))


@pytest.mark.parametrize("before,after", [(0,0), (7,14), (14,28), (20,40), (56,76), (73,93), (93,113)])
def test_cash_seal_cap(before, after):
    c = Campaign(201, money=before, consumables=(Offer(3,4),))
    c.use(0, (), hand_indices=tuple(range(c.hand_limit)))
    assert c.money == after and not c.consumables


@pytest.mark.parametrize("level", sorted(ROOMS))
def test_start_and_all_level_transitions(level):
    c = Campaign(level, seed=12)
    role, difficulty = divmod(level, 100)
    room = difficulty + (5 if role > 1 else 0)
    assert c.round_id == 100 * level + 1
    assert c.target == (120 if level == 101 else 150)
    assert (c.money, c.hands) == (15 if role == 1 else 5, 3 if role == 2 else 4)
    assert c.discards == (3 if room >= 7 else 4)
    assert c.hand_limit == (10 if role == 5 else 8)
    assert c.max_jokers == {2: 6, 5: 4}.get(role, 5)
    assert c.jokers == c.consumables == c.offers == ()
    assert c.levels == dict.fromkeys(range(4, 13), 1)
    assert len(c.deck) == (40 if role == 3 else 52)
    assert max(card.number for card in c.deck) == (10 if role == 3 else 13)
    if role == 6:
        assert Counter(v.suit for v in c.deck) == {1: 26, 4: 26}
    assert len(c.room.targets) == (6, 8, 10, 20, 20, 22, 24, 24)[room - 1]
    assert c.room.shop_id == (100 if room <= 5 else 100 + room)
    assert c.room.reward == (4 if room <= 3 else 3)
    assert c.room.hell_start == (0 if room <= 3 else 13 if room <= 6 else 15)
    for i in range(1, len(c.room.targets) + 1):
        assert c.in_hell == (0 < c.room.hell_start <= i)
        c.finish_round(c.target, 1, discards_left=2)
        if i < len(c.room.targets):
            assert c.phase == "shop" and len(c.offers) == 4
            assert c.round_id == level * 100 + i + 1
            c.next_round()
    assert c.phase == "won"
    with pytest.raises(ValueError):
        c.next_round()


def test_data_size_and_non_monotone_goal():
    assert len(ROOMS) == 23 and sum(len(r.targets) for r in ROOMS.values()) == 484
    assert ROOMS[108].targets[17:19] == (120000, 110000)
    with pytest.raises(ValueError):
        Campaign(204)
    with pytest.raises(ValueError):
        Campaign(101, round_index=7)


def test_observed_10415_to_10416_and_replay_shop():
    c = Campaign(104, round_index=15, money=2, levels={7: 5})
    assert c.target == 32000
    assert c.finish_round(37655, 2, offers=OBSERVED, played=((7, 14), (8, 1))) == 5
    assert (c.round_id, c.target, c.money, c.refresh_cost) == (10416, 35000, 7, 4)
    assert [o.price for o in c.offers] == [2, 5, 3, 3]
    c.buy(2)
    assert c.offers[2] is None and c.levels[10] == 2 and c.drinks_used == 1
    with pytest.raises(ValueError):
        c.buy(2)
    c.refresh(offers=OBSERVED)
    assert c.refresh_cost == 5 and c.money == 0
    with pytest.raises(ValueError):
        c.refresh()
    c.next_round()
    assert c.played == {7: 14, 8: 1}
    assert c.finish_round(34999, 0) == 0
    assert c.phase == "lost"
    with pytest.raises(ValueError):
        c.buy(0)


@pytest.mark.parametrize("round_index,balance,hands,discards,after", [
    (1, 5, 3, 3, 17), (2, 18, 3, 1, 28), (6, 25, 3, 4, 38), (10, 26, 2, 4, 37),
])
def test_recorded_401_income(round_index,balance,hands,discards,after):
    c=Campaign(401,round_index=round_index,money=balance)
    c.finish_round(c.target,hands,discards_left=discards)
    assert c.money==after


def test_round_growth_limits_and_economy():
    c = Campaign(401, money=25, jokers=tuple(Joker(i) for i in (21, 23, 48, 55, 70)))
    assert (c.hands, c.discards, c.hand_limit) == (3, 7, 10)
    with pytest.raises(ValueError):
        c.finish_round(150, 2)
    assert c.phase == "round"
    assert c.finish_round(150, 2, discards_left=4, held=(Card(1, 2, 6),)) == 3 + 2 * 2 + 4 + 3
    assert (c.jokers[1].factor, c.jokers[3].factor) == (1.3, 1.1)


def test_eternal_and_negative_capacity():
    c = Campaign(106, money=100, jokers=tuple(Joker(i) for i in range(1, 6)))
    c.finish_round(150, 1, offers=(Offer(1, 31, 5, True), *OBSERVED[1:]))
    before = (c.jokers, c.offers, c.money)
    with pytest.raises(ValueError, match="No informant slot"):
        c.buy(0)
    assert (c.jokers, c.offers, c.money) == before
    c.sell_joker(0)
    c.buy(0)
    assert c.max_jokers == 6 and len(c.jokers) == 5
    before = c.money
    with pytest.raises(ValueError):
        c.sell_joker(4)
    assert c.money == before
    c.buy(1)
    assert c.eternal[4] and c.jokers[4].id == 31 and c.jokers[5].id == 33


@pytest.mark.parametrize("sku", range(1, 19))
def test_seals_visible_targets_only(sku):
    c = Campaign(consumables=(Offer(3, sku),), jokers=(Joker(16),))
    if sku != 4:
        with pytest.raises(ValueError):
            c.use(0, (2,), hand_indices=(0, 1))
        assert c.consumables
    c.use(0, () if sku == 4 else (0,), hand_indices=(0, 1))
    assert c.jokers[0].factor == 1.1 and not c.consumables
    if sku in (16, 18):
        assert len(c.deck) == (53 if sku == 16 else 51)
    elif sku == 4:
        assert c.money == 30
    elif 5 <= sku <= 8:
        assert c.deck[0].suit == (3, 4, 2, 1)[sku - 5]
    elif 13 <= sku <= 15:
        assert c.deck[0].edition == sku - 11
    else:
        assert c.deck[0].buff


def test_build_respects_eternal_slots():
    c = Campaign(104, money=7, jokers=tuple(Joker(i) for i in (1, 2, 3, 4, 5)),
                 eternal=(True, False, False, False, False))
    c.finish_round(c.target, 1, offers=(Offer(1, 58, 1), *OBSERVED[1:]))
    actions = Market().build(c)
    assert all(a in {"buy", "refresh", "replace", "sell", "swap", "sell_seal"} for a in actions)
    assert c.money >= 0 and c.phase == "shop"
    assert 1 in [j.id for j, tag in zip(c.jokers, c.eternal) if tag]


@pytest.mark.parametrize("level", [101,106,107,108,201,503])
def test_shop_layout_applies_on_entry_and_every_refresh(level):
    kinds = [set() for _ in range(4)]
    for seed in range(64):
        campaign = Campaign(level,seed=seed,money=50)
        campaign.finish_round(campaign.target,1)
        for _ in range(3):
            for seen, offer in zip(kinds,campaign.offers,strict=True):
                seen.add(offer.item_type)
            campaign.refresh()
    assert kinds == [{1,2,3},{1,2,3},{2},{3}]


def test_rolls_reproducible_and_refresh_growth():
    left, right = (Campaign(104, seed=712, jokers=(Joker(58, chips=20),)) for _ in range(2))
    for c in (left, right):
        c.finish_round(150, 2)
        assert all(not offer.eternal for offer in c.offers)
        c.refresh()
        assert c.jokers[0] == Joker(58, chips=40, factor=1.1)
        assert c.refresh_cost == 5
    assert left.offers == right.offers


def test_seal_capacity_and_sale_refund():
    c = Campaign(104, money=10, consumables=(Offer(3, 5), Offer(3, 4)))
    c.finish_round(150, 1, offers=OBSERVED)
    balance = c.money
    with pytest.raises(ValueError):
        c.buy(0)
    assert c.money == balance and c.offers == OBSERVED
    c.sell_consumable(1)
    c.buy(0)
    assert c.money == balance + 3 - 2
    assert c.consumables == (Offer(3, 5), Offer(3, 7))


def test_use_seals_updates_round_without_changing_pile():
    c = Campaign(consumables=(Offer(3, 2), Offer(3, 4)))
    e = RoundEnv.from_campaign(c)
    e.reset(12)
    before = e.pile[:]
    actor = Market()
    actor.weights[:] = 0
    actor.weights[..., 1502] = actor.weights[..., 1504] = 1
    actor.weights[..., 1582] = 1
    s = actor.use_seals(c, e)
    assert s.money == c.money == 30
    assert sum(card.buff == 2 for card in s.hand) == 2
    assert e.pile == before and e.deck == c.deck and not c.consumables
    assert actor.use_seals(c, e) == s
