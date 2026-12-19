"""Red-vine scoring regressions, including recorded rounds 10415 and 20106."""
from dataclasses import asdict
from itertools import combinations
from random import Random

import pytest

from plans.silver_city.src.services.red_vine.score import (
    Card, Joker, base_score, new_joker, recognize, score,
)
from tools.silver_red_vine_replay import AFTER_DISCARD, OPENING


def cards(numbers):
    return tuple(Card(n, i % 4 + 1) for i, n in enumerate(numbers))


def play(hand, *joker_ids, **kwargs):
    return score(hand, tuple(range(len(hand))), {}, tuple(new_joker(i) for i in joker_ids), **kwargs)


@pytest.mark.parametrize("numbers,m54,m56,steps,kind,level,points", [
    ((12,12,10,6,5),96,181,6,11,5,230943),
    ((12,12,11,10,9),104,193,7,11,5,270567),
    ((11,10,10,8,3),112,205,8,11,5,303279),
    ((1,1,9,8,7),120,217,8,11,5,323594),
    ((12,10,10,10,9),128,229,9,9,7,549671),
])
def test_recorded_rounds_10721_to_10724(numbers,m54,m56,steps,kind,level,points):
    # Printed decimal multipliers such as 2.8 lose the client's low-order bits.
    # Reproduce the cumulative bonuses and floor the unrounded product.
    factor = 1.
    for _ in range(steps):
        factor += .3
    lineup = (Joker(54, mult=m54), Joker(56, mult=m56), Joker(40, edition=4),
              Joker(33, edition=3), Joker(61, chips=50), Joker(23, edition=5, factor=factor))
    result = score(cards(numbers), (0,1,2,3,4), {kind:level}, lineup)
    assert (result.kind, result.points) == (kind, points)
    from plans.silver_city.src.services.red_vine.scoring_batch import evaluate
    assert list(evaluate(cards(numbers), {kind:level}, lineup))[-1] == ((0,1,2,3,4), kind, points)


def test_recorded_round_30117_four_fingers_excludes_the_eight():
    hand = (Card(8,4), Card(5,2), Card(4,2), Card(3,2), Card(2,1))
    lineup = (Joker(54,mult=64), Joker(61,chips=200), Joker(18,edition=3),
              Joker(67), Joker(62,mult=36))
    assert recognize(hand,range(5),lineup)==(8,(1,2,3,4))
    result = score(hand,tuple(range(5)),{8:3},lineup,deck_counts={0:40})
    assert result.points==87360
    assert recognize(hand,range(5),lineup+(Joker(15),))==(8,(0,1,2,3,4))


def test_four_fingers_only_excludes_unrelated_cards():
    flush = tuple(Card(n,1) for n in (1,10,7,4))+(Card(2,3),)
    assert recognize(flush,range(5),(Joker(18),))==(7,(0,1,2,3))
    assert recognize(cards((6,5,4,3,2)),range(5),(Joker(18),))==(8,(0,1,2,3,4))
    assert recognize(cards((1,10,4,3,2)),range(5),(Joker(18),))==(8,(0,2,3,4))


def test_recorded_round_20106_immediate_upgrade():
    levels = {11: 2}
    args = ((Card(12, 2), Card(12, 4)), (0, 1), levels, (Joker(41), Joker(63, edition=2)))
    assert score(*args).points == 2185
    result = score(*args, rng=Random(1))
    assert result.points == 2730
    assert result.level_ups == (11,)
    assert levels == {11: 2}


def test_recorded_round_10415():
    lineup = (Joker(62, mult=52), Joker(51), Joker(34), Joker(3), Joker(66))
    levels = {7: 5}
    first = score(tuple(Card(**asdict(c)) for c in OPENING), (2, 3, 4, 5, 6), levels, lineup)
    assert (first.kind, first.chips, first.mult, first.points) == (8, 75, 93, 6975)
    assert not first.unsupported
    assert first.jokers[0].mult == 56 and lineup[0].mult == 52
    second = score(tuple(Card(**asdict(c)) for c in AFTER_DISCARD), (0, 2, 3, 5, 6),
                   levels, first.jokers)
    assert (second.kind, second.chips, second.mult, second.points) == (7, 295, 104, 30680)
    assert not second.unsupported
    assert first.points + second.points == 37655
    assert second.jokers[0].mult == 60
    assert levels == {7: 5}


@pytest.mark.parametrize("numbers,kind,scoring", [
    ([1, 2, 3, 4, 5], 8, (0, 1, 2, 3, 4)),
    ([1, 13, 12, 11, 10], 8, (0, 1, 2, 3, 4)),
    ([1, 13, 12, 2, 3], 12, (0,)),
    ([9, 9, 8, 9, 9], 5, (0, 1, 3, 4)),
    ([9, 9, 8, 9, 8], 6, (0, 1, 2, 3, 4)),
    ([9, 9, 7, 9, 8], 9, (0, 1, 3)),
    ([9, 8, 7, 9, 8], 10, (0, 1, 3, 4)),
    ([9, 8, 7, 9, 4], 11, (0, 3)),
    ([2, 4, 1, 9, 11], 12, (2,)),
])
def test_priority_and_scoring_members(numbers, kind, scoring):
    hand = cards(numbers)
    assert recognize(hand, (4, 1, 2, 0, 3)) == (kind, scoring)
    assert play(hand, 15).scoring == tuple(range(5))


def test_suit_wildcard_stone_and_rule_modifiers():
    assert play(tuple(Card(n, 4) for n in [1, 2, 3, 4, 5])).kind == 4
    assert play(tuple(Card(n, 4) for n in [1, 2, 3, 6, 8])).kind == 7
    hand = (Card(1, 4), Card(2, 4), Card(4, 3), Card(5, 1, 3))
    assert play(hand, 18, 20, 29).kind == 4
    assert play(hand, 18, 20).kind == 7
    assert play(hand, 18, 29).kind == 8
    assert play(hand, 20, 29).kind == 12
    hand = (Card(1, 1), Card(1, 2, 8), Card(5, 3))
    result = play(hand)
    assert (result.kind, result.scoring, result.chips) == (12, (0, 1), 71)
    assert play((Card(2, 1, 8),)).chips == 60


def test_buffs_retrigger_held_card_and_editions():
    hand = (Card(11, 2, 2), Card(7, 1, 5))
    play_one = score(hand, (0,), {}, (Joker(34),))
    assert (play_one.chips, play_one.mult, play_one.points) == (90, 1.5, 135)
    assert play(hand, 34).points == 90
    assert play((Card(2, 2, 1, 3),), 2, 27).mult == 25
    assert play((Card(1, 1, 3),), 1, 2, 3, 4).mult == 13
    assert play((Card(12, 3, 4),), 35).mult == 4
    assert play((Card(2, 3, 0, 4),)).points == 18


def test_triggers_growth_and_order():
    hand = cards([5, 5, 6, 5, 6])
    assert play(hand, 5, 6, 7).mult == 6 + 8 + 12 + 10
    assert play(hand, 42, 40, hands_left=1).mult == 6 * 3 + 6
    assert play(hand, 40, 42, hands_left=1).mult == (6 + 6) * 3
    assert play(hand, 54).jokers[0].mult == 8
    assert play(cards([2, 3, 4, 5, 6]), 28).jokers[0].chips == 15
    assert play(cards([6, 3, 5]), 71).jokers[0].mult == 10
    assert play(cards([6, 3, 5]), 56).jokers[0].mult == 13
    assert play(cards([6, 3, 5]), 64).chips == 56


def test_state_updates_and_random_reproducibility():
    hand = (Card(7, 1, 7), Card(7, 2, 1))
    plain = play(hand, 47, 50, 68)
    assert plain.extra_discards == 1
    assert plain.buff_updates == ((0, 0), (1, 0))
    assert plain.random_effects and plain.money_delta == 0
    rolled = play(hand, 47, 50, 68, rng=Random(1))
    assert rolled == play(hand, 47, 50, 68, rng=Random(1))
    assert rolled.points > plain.points and rolled.jokers[2].factor == 1.2
    assert play((Card(12, 1, 4),), 66, rng=Random(1)).destroyed == (0,)
    assert play(cards([4, 4, 2, 2]), 52, played={10: 3}).level_ups == (10,)
    assert play(cards([4]), 53, previous_kind=12).money_delta == 7
    assert play(cards([4]), 57, rng=Random(8)).buff_updates


def test_incomplete_state_or_unknown_effects():
    assert play(cards([2]), 44).unsupported
    assert not play(cards([2]), 44, deck_counts={0: 50, 2: 2}).unsupported
    assert play(cards([2]), 999).unsupported
    assert play(cards([5, 5, 5, 5, 5])).unsupported
    assert play((Card(2, 1, seal=2),)).unsupported


@pytest.mark.parametrize("slots", [(), (-1,), (1, 1), (8,), tuple(range(6))])
def test_invalid_selection(slots):
    with pytest.raises(ValueError):
        score(cards(range(1, 9)), slots, {}, ())


def test_all_subsets_and_catalog_ids():
    hand = tuple(Card(**asdict(c)) for c in OPENING)
    actions = [s for n in range(1, 6) for s in combinations(range(8), n)]
    assert len(actions) == 218
    for slots in actions:
        result = score(hand, slots, {}, ())
        assert (result.kind, result.scoring) == recognize(hand, slots)
        assert 0 < result.points
        assert set(result.scoring) <= set(slots)
    for i in range(1, 73):
        r = play(cards([9, 8, 7, 6, 5]), i, deck_counts={0: 52}, played={})
        assert not r.unsupported, i
        assert (r.base_chips, r.base_mult) == base_score(r.kind, 1)
