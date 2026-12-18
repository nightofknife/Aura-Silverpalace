"""Differential checks between native rollouts and the offline Python scorer."""
from dataclasses import replace
from random import Random
import os
import subprocess

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine.env import subsets
from plans.silver_city.src.services.red_vine.score import Card, Joker, score
from plans.silver_city.src.services.red_vine.scoring_batch import _growth, evaluate
from tools.red_vine_native.build import SOURCE, compile_source


@pytest.fixture(scope="module")
def checker(tmp_path_factory):
    folder = tmp_path_factory.mktemp("red_vine_score")
    exe = folder / ("check.exe" if os.name == "nt" else "check")
    try:
        return compile_source(SOURCE / "score_check.cpp", exe)
    except FileNotFoundError as error:
        pytest.skip(f"No C++17 compiler: {error}")


class NativeDraws:
    """Supply exactly the same raw MT19937 words to the Python rule engine."""
    def __init__(self, seed):
        self.words = iter(np.random.RandomState(seed).randint(0, 2**32, size=128, dtype=np.uint32))

    def random(self):
        return int(next(self.words)) / 2**32

    def randint(self, a, b):
        assert (a, b) == (1, 8)
        return 1 + (int(next(self.words)) >> 29)


def fields(hand, jokers, levels, history, counts, context):
    for c in hand:
        yield from (c.number, c.suit, c.buff, c.edition, c.seal, c.buff_value, c.extra)
    for i, j in enumerate(jokers):
        yield from (j.id, j.edition, j.chips, j.mult, j.factor, i % 2)
    yield from levels.values()
    yield from history.values()
    yield from counts.values()
    yield from context.values()


def case(hand, slots, jokers, seed=-1, *, levels=None):
    levels = {**dict.fromkeys(range(4, 13), 1), **(levels or {})}
    played = dict.fromkeys(range(4, 13), 3)
    counts = dict(enumerate([32, 4, 2, 1, 2, 2, 2, 1, 2]))
    ctx = dict(hands_left=1, discards_left=3, money=7, deck_left=20, marked_played=3, previous_kind=12)
    row = [seed, sum(1 << i for i in slots), len(hand), len(jokers)]
    row.extend(fields(hand, jokers, levels, played, counts, ctx))
    result = score(hand, slots, levels, jokers, **ctx, played=played, deck_counts=counts,
                   rng=NativeDraws(seed) if seed >= 0 else None)
    state = [int(not result.unsupported)]
    if not result.unsupported:
        state.extend((result.kind, result.points, *_growth(jokers, result)))
    else:
        state.extend((result.kind, 0, 0, 0, 0))
    if seed >= 0 and not result.unsupported:
        ctx["discards_left"] += result.extra_discards
        ctx["money"] += result.money_delta
        ctx["marked_played"] += sum(bool(hand[i].buff) for i in slots)
        ctx["previous_kind"] = result.kind
        played[result.kind] += 1
        for kind in result.level_ups:
            levels[kind] += 1
        hand = list(hand)
        for i, buff in result.buff_updates:
            hand[i] = replace(hand[i], buff=buff)
        for i in result.destroyed:
            hand[i] = replace(hand[i], number=0)
        jokers = result.jokers
    state.extend(fields(hand, jokers, levels, played, counts, ctx))
    return " ".join(map(str, row)), state


def compare(checker, cases):
    requests, expected = zip(*cases)
    proc = subprocess.run([str(checker)], text=True, input="\n".join(requests) + "\n",
                          capture_output=True, check=True, timeout=60)
    rows = proc.stdout.splitlines()
    assert len(rows) == len(expected)
    for raw, ref, request in zip(rows, expected, requests):
        actual = list(map(float, raw.split()))
        assert actual[0] == ref[0], request
        if ref[0]:
            assert actual[1:3] == ref[1:3], request
        assert actual[3:] == pytest.approx(ref[3:], rel=1e-13, abs=1e-12), request


def test_plain_cards_once_per_participating_card():
    # Recorded 10506: both tens retrigger, but PlainCards only adds 6 / 4.
    hand = (Card(1, 1), Card(12, 4), Card(10, 2), Card(10, 4), Card(7, 3))
    js = (Joker(54, mult=24), Joker(72, chips=6, mult=4), Joker(56, mult=5), Joker(27, 2))
    slots = (0, 1, 2, 3, 4)
    r = score(hand, slots, {}, js)
    assert (r.scoring, r.chips, r.mult, r.points) == ((2, 3), 126, 55, 6930)
    assert list(evaluate(hand, {}, js, with_growth=True))[-1] == (slots, 11, 6930, (0, 20, 0))
    mixed = (Card(10, 2, 2), Card(10, 4))
    for order, mult in [((Joker(72), Joker(23, factor=2)), 8),
                        ((Joker(23, factor=2), Joker(72)), 6)]:
        result = score(mixed, (0, 1), {}, order)
        assert (result.chips, result.mult) == (83, mult)
        assert list(evaluate(mixed, {}, order))[-1][2] == 83 * mult


def test_plain_cards_native_preview_and_execution(checker):
    hand = (Card(1, 1), Card(12, 4), Card(10, 2), Card(10, 4), Card(7, 3))
    js = (Joker(54, mult=24), Joker(72, chips=6, mult=4), Joker(56, mult=5), Joker(27, 2))
    compare(checker, (case(hand, (0, 1, 2, 3, 4), js, seed) for seed in (-1, 42)))


def test_preview_all_actions_and_growth(checker):
    hand = (Card(1, 1, 3, 2), Card(12, 1), Card(13, 1, 0, 3), Card(11, 1, 2),
            Card(10, 1), Card(11, 2, 5), Card(11, 3, 7), Card(10, 3, 1))
    builds = (
        (Joker(62, mult=52), Joker(51), Joker(34), Joker(3), Joker(66)),
        (Joker(23, 4, factor=1.6), Joker(58, 2, chips=280, factor=2.3),
         Joker(55, 3, factor=2.9), Joker(56, 5, mult=27), Joker(71, 4, mult=150)),
        (Joker(18), Joker(29), Joker(20), Joker(31), Joker(47)),
    )
    compare(checker, (case(hand, slots, js, levels={7: 5}) for js in builds for slots in subsets(8)))


def test_seeded_effects_and_catalog(checker):
    rng = Random(4501)
    cases = []
    for i in range(720):
        n = rng.randint(5, 10)
        hand = tuple(Card(rng.randint(1, 13), rng.randint(1, 4), rng.randint(0, 8),
                          rng.randint(0, 5), 0, rng.choice([0, 4]), rng.choice([0, 3])) for _ in range(n))
        js = tuple(Joker(k, rng.randint(1, 5), rng.randint(0, 80),
                         rng.randint(0, 140), rng.randint(10, 80) / 10)
                   for k in [i % 72 + 1] + rng.sample(range(1, 73), 5))
        slots = rng.choice(subsets(n))
        cases.append(case(hand, slots, js, i, levels={7: 6, 8: 2, 12: 4}))
    for i in range(32):
        hand = (Card(12, 1, 4), Card(12, 2, 7), Card(8, 3, 8), Card(8, 4, 0))
        js = tuple(Joker(j) for j in (15, 34, 41, 47, 50, 65, 66, 68))
        cases.append(case(hand, (0, 1, 2, 3), js, i))
        cases.append(case(hand, (3,), (Joker(53), Joker(57)), i))
    compare(checker, cases)


def test_unsupported_never_commits(checker):
    cases = []
    for hand, js in [
        ((Card(9, 1, seal=1),), (Joker(41),)),
        ((Card(1, 2),) * 5, (Joker(50),)),
        ((Card(1, 2),) * 3 + (Card(2, 2),) * 2, (Joker(54),)),
        ((Card(7, 4),), (Joker(99),)),
    ]:
        cases.append(case(hand, tuple(range(len(hand))), js, 1))
    compare(checker, cases)
