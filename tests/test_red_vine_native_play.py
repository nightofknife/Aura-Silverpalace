"""Differential check against every Python candidate, including tied wins."""
from dataclasses import astuple, replace
from pathlib import Path
import subprocess

import numpy as np
import pytest

from tools.red_vine_native.build import compile_source

from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.policy import Policy, candidates, describe
from plans.silver_city.src.services.red_vine.scenarios import training_round
from plans.silver_city.src.services.red_vine.score import Card, Joker


@pytest.fixture(scope="module")
def check_exe(tmp_path_factory):
    work = tmp_path_factory.mktemp("play_net")
    src = Path(__file__).resolve().parents[1] / "tools/red_vine_native/play_check.cpp"
    exe = work / "play_check.exe"
    try:
        return compile_source(src, exe)
    except FileNotFoundError as exc:
        pytest.skip(str(exc))


def _line(s):
    rid = s.round_id
    goals = ROOMS[rid // 100].targets
    next_goal = goals[rid % 100] if rid % 100 < len(goals) else 0
    row = [rid, s.score, s.target, next_goal, len(s.hand), len(s.jokers), s.hands, s.discards,
           s.money, s.deck_count, s.marked_played, s.previous_kind]
    for values, size in ((s.levels, 13), (dict(s.played), 13), (dict(s.deck_counts), 9)):
        row.extend(values.get(i, 0) for i in range(size))
    for obj in (*s.hand, *s.jokers):
        row.extend(astuple(obj))
    return " ".join(map(str, row))


def _mask(move):
    return sum(1 << i for i in move.slots) | ((move.op == "discard") << 30)


def _observations():
    for seed in range(8050, 8074):
        env = training_round(seed)
        s = env.reset(seed)
        yield replace(s, score=(seed % 3) * s.target // 4, hands=seed % s.hands + 1,
                      discards=seed % 5)
    yield replace(s, round_id=10420, target=1, score=0, discards=0)
    yield replace(s, round_id=10416, target=1, score=0, discards=4, jokers=(Joker(23), Joker(56)))
    yield replace(s, round_id=10416, hand=(Card(1, 1), Card(2, 3, 8), Card(3, 1, 3), Card(11, 2, 1)),
                  jokers=(Joker(22), Joker(31), Joker(47)), target=8000, discards=3, score=0)
    yield replace(s, score=0, deck_count=0, hand=(Card(1, 2), Card(12, 4)))


def test_joint_rankings_match_native_campaign(check_exe):
    from plans.silver_city.src.services.red_vine.joint import JointPolicy
    from tools.refine_red_vine_joint import observations
    model = JointPolicy()
    weights = np.concatenate([arr.ravel() for layer in model.layers for arr in layer] + [model.net[-9:]])
    states = [*_observations(), *observations()]
    payload = "\n".join([" ".join(map(str, weights)), *map(_line, states)]) + "\n"
    out = subprocess.run([str(check_exe), "joint"], input=payload, text=True,
                         capture_output=True, check=True)
    for s, row in zip(states, out.stdout.splitlines(), strict=True):
        values = {_mask(m): q for m,q in model.base_hands(s)}
        best, *pairs = row.split()
        assert set(map(int, pairs[::2])) == values.keys()
        np.testing.assert_allclose(np.asarray(pairs[1::2], np.float32),
                                   [values[int(i)] for i in pairs[::2]], rtol=1e-5, atol=2e-6)
        assert values[int(best)] >= max(values.values()) - 2e-6


def test_all_native_action_values(check_exe):
    policy = Policy()
    weights = np.concatenate([arr.ravel() for layer in policy.layers for arr in layer])
    states = list(_observations())
    payload = "\n".join([" ".join(map(str, weights)), *map(_line, states)]) + "\n"
    out = subprocess.run([str(check_exe)], input=payload, text=True, capture_output=True, check=True)
    rows = out.stdout.splitlines()
    assert len(rows) == len(states)
    for s, row in zip(states, rows):
        moves = candidates(s)
        values = policy.values(describe(s, moves))
        best, *pairs = row.split()
        assert list(map(int, pairs[::2])) == list(map(_mask, moves))
        np.testing.assert_allclose(np.array(pairs[1::2], dtype=np.float32), values,
                                   rtol=1e-5, atol=2e-6, err_msg=str(s))
        assert int(best) == _mask(moves[int(values.argmax())])
