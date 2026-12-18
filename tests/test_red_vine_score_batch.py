"""Differential tests for the accelerated candidate path."""
import json
from pathlib import Path
from random import Random

import pytest

from plans.silver_city.src.services.red_vine.env import subsets
from plans.silver_city.src.services.red_vine.score import Card, Joker, new_joker, score
from plans.silver_city.src.services.red_vine.scoring_batch import _FAST, evaluate


def test_live_105_scores():
    """Recorded score deltas for the 24 hands played in a single 20-round game."""
    path = Path(__file__).parent / "fixtures" / "red_vine_105.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    assert len(rows) == 24 and {r["round_id"] for r in rows} == set(range(10501, 10521))
    for r in rows:
        hand = tuple(Card(*c) for c in r["hand"])
        jokers = tuple(Joker(*j) for j in r["jokers"])
        levels = dict(enumerate(r["levels"], 4))
        slots = tuple(r["slots"])
        ctx = {k: r[k] for k in ("hands_left", "discards_left", "money", "deck_left")}
        direct = score(hand, slots, levels, jokers, **ctx)
        assert not direct.unsupported
        batch = {s: p for s, _, p in evaluate(hand, levels, jokers, **ctx)}
        assert direct.points == batch[slots] == r["points"], r["round_id"]


def compare(hand, levels, jokers, **ctx):
    expected = []
    attributes = []
    for slots in subsets(len(hand)):
        result = score(hand, slots, levels, jokers, **ctx)
        if not result.unsupported:
            expected.append((slots, result.kind, result.points))
            attributes.append(tuple(sum(getattr(b, key)-getattr(a, key)
                                        for a, b in zip(jokers, result.jokers, strict=True))
                                    for key in ("chips", "mult", "factor")))
    assert list(evaluate(hand, levels, jokers, **ctx)) == expected
    extended = list(evaluate(hand, levels, jokers, with_growth=True, **ctx))
    assert [row[:3] for row in extended] == expected
    for row, actual in zip(extended, attributes, strict=True):
        assert row[3] == pytest.approx(actual)


@pytest.mark.parametrize("ids", [
    (), (62, 51, 34, 3, 66), (20, 9, 71, 15, 48), (35, 34, 33, 72),
    (54, 11, 12, 7, 5), (26, 27, 51, 56, 60), (19, 30, 8, 9, 14),
    (15, 18, 29), (37, 44), (52, 53), (999,),
])
def test_differential_duplicate_cards_and_wildcards(ids):
    hand = (Card(8, 3), Card(8, 3), Card(8, 3), Card(8, 3), Card(9, 3),
            Card(10, 1, 3), Card(11, 3, 5), Card(12, 3, 4))
    compare(hand, {4: 3, 7: 5}, tuple(new_joker(i) for i in ids))


def test_differential_all_fast_ids_over_randomized_modifiers():
    rng = Random(452)
    for index, joker_id in enumerate(sorted(_FAST)):
        hand = tuple(Card(rng.randint(1, 13), rng.randint(1, 4), rng.randint(0, 7),
                          rng.randint(0, 4)) for _ in range(6 + index % 3))
        jokers = tuple(new_joker(i) for i in [joker_id] + rng.sample(sorted(_FAST), 4))
        compare(hand, {7: 5, 10: 4}, jokers, discards_left=index % 5, played={})


def test_differential_empty_unknown_and_nondefault_states():
    compare((), {}, ())
    compare((Card(9, 1, seal=3), Card(1, 1)), {}, ())
    compare((Card(8, 3, 8), Card(10, 2)), {}, (Joker(66, factor=1.3),))
    compare((Card(1, 1),) * 5 + (Card(9, 2),), {}, (Joker(62),))
    compare((Card(11, 1), Card(12, 2), Card(1, 3)), {}, (Joker(33, 4),))


def test_growth_factor_and_edition_order_do_not_fall_back(monkeypatch):
    from itertools import permutations
    from plans.silver_city.src.services.red_vine import scoring_batch

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("Unnecessary slow scoring for a growth lineup")

    monkeypatch.setattr(scoring_batch, "score", unexpected_fallback)
    hand = (Card(1, 1, 3, 2), Card(12, 1), Card(13, 1, 0, 3), Card(11, 1, 2),
            Card(10, 1), Card(11, 2, 5), Card(11, 3, 7), Card(10, 3, 1))
    jokers = (Joker(23, 4, factor=1.6), Joker(58, 2, chips=280, factor=2.3),
              Joker(55, 3, factor=2.9), Joker(56, 5, mult=27), Joker(71, 4, mult=150))
    for order in permutations(jokers):
        compare(hand, {7: 4, 12: 5}, order)


def test_grown_jokers_and_editions_across_the_catalog():
    rng = Random(12345)
    for index, joker_id in enumerate(sorted(_FAST)):
        hand = tuple(Card(rng.randint(1, 13), rng.randint(1, 4), rng.randint(0, 7),
                          rng.randint(0, 5)) for _ in range(6 + index % 3))
        ids = [joker_id] + rng.sample(sorted(_FAST), 4)
        jokers = tuple(Joker(i, rng.randint(1, 5), rng.randint(0, 80),
                             rng.randint(0, 140), rng.randint(10, 80) / 10) for i in ids)
        compare(hand, {7: 5, 10: 4}, jokers, discards_left=index % 5, played={},
                hands_left=1, deck_counts={0: 37, 2: 2, 4: 6, 5: 1, 8: 3})
