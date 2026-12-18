"""Training environment and fitted policy tests. No native client or game connection."""
from dataclasses import replace

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.env import RoundEnv, legal_actions
from plans.silver_city.src.services.red_vine.policy import Policy, candidates, describe
from plans.silver_city.src.services.red_vine.scenarios import resume, training_round
from plans.silver_city.src.services.red_vine.score import Card, Joker
from tools.silver_red_vine_replay import OPENING, AFTER_DISCARD


def test_env_replays_actual_hands():
    for cards, before, expected in [(OPENING, 52, 6975), (AFTER_DISCARD, 56, 30680)]:
        loadout = resume()
        loadout.deck = tuple(Card(c.number, c.suit, c.buff, c.edition) for c in cards)
        loadout.jokers = (replace(loadout.jokers[0], mult=before), *loadout.jokers[1:])
        env = RoundEnv.from_campaign(loadout)
        state = env.reset(1)
        kind = 8 if before == 52 else 7
        action = max((m for m in candidates(state) if m.kind == kind), key=lambda m: m.points)
        assert action.points == expected
        after, gain, done, info = env.step(action.action)
        assert after.score == expected and gain == pytest.approx(expected / state.target)
        assert after.jokers[0].mult == before + 4
        assert state.jokers[0].mult == before
        assert info["result"].points == action.points
        assert dict(after.played)[action.kind] == dict(state.played)[action.kind] + 1


def test_round_transition_counts_and_invalid_actions():
    env = RoundEnv.from_campaign(Campaign(104))
    s = env.reset(123)
    assert len(list(legal_actions(s))) == 436
    assert s.deck_count == 44 and len(s.hand) == 8
    for action in [('buy', (1,)), ('play', (8,)), ('discard', (1, 1)), ('play', ()),
                   ('play', (True,)), ('discard', tuple(range(6)))]:
        with pytest.raises(ValueError):
            env.step(action)
        assert env.state == s
    for i in range(4):
        t, r, done, info = env.step(('discard', (0, 1, 2)))
        assert not done and r == 0 and t.score == 0 and t.discards == 3 - i
        assert t.deck_count == 44 - 3*(i+1)
    assert len(list(legal_actions(t))) == 218
    with pytest.raises(ValueError):
        env.step(('discard', (0,)))
    assert env.reset(123) == s


def test_discard_effects_and_terminal_state():
    env = RoundEnv(deck=[Card(8, 1, 1)]*10, target=1, jokers=(Joker(22), Joker(31), Joker(25)))
    env.reset(0)
    s, _, _, _ = env.step(('discard', (0, 1)))
    assert s.jokers[0].chips == 10 and s.money == 5
    s, r, done, info = env.step(('play', (1,)))
    assert done and info['won'] and not list(legal_actions(s))
    assert r == pytest.approx(2.12)
    with pytest.raises(ValueError):
        env.step(('play', (1,)))


def test_inference_uses_public_observation_only():
    env = RoundEnv.from_campaign(resume())
    s = env.reset(99)
    assert len(env.deck) == 51 and s.deck_count == 43
    agent = Policy()
    moves = candidates(s)
    assert {m.action for m in moves} == set(legal_actions(s))
    values = agent.values(describe(s, moves))
    assert np.isfinite(values).all()
    predicted = agent(s)
    assert predicted == moves[int(values.argmax())].action
    env.pile.reverse()
    assert predicted == agent(env.state)
    assert predicted in legal_actions(s)


@pytest.mark.parametrize("level", [101, 203, 303, 401, 502, 603])
def test_all_actions_including_when_a_win_is_available(level):
    s = RoundEnv.from_campaign(Campaign(level)).reset(26)
    s = replace(s, target=1)
    moves = candidates(s)
    assert len(moves) == len(set(legal_actions(s)))
    assert {m.action for m in moves} == set(legal_actions(s))
    assert all(m.op == "discard" or m.points >= 1 for m in moves)
    assert describe(s, moves).shape == (len(moves), 55)


def test_policy_does_not_override_network_action(monkeypatch):
    agent = Policy()
    s = RoundEnv.from_campaign(resume()).reset(31)
    moves = candidates(s)
    idx = next(i for i, m in enumerate(moves) if m.action == ("discard", (0, 2, 6)))
    monkeypatch.setattr(agent, 'values', lambda x: np.arange(len(x)) == idx)
    assert agent(s) == ("discard", (0, 2, 6))


def test_winning_actions_carry_different_persistent_state():
    c = Campaign(203, jokers=(Joker(56, mult=5), Joker(23)))
    s = replace(RoundEnv.from_campaign(c).reset(45), target=1)
    moves = candidates(s)
    x = describe(s, moves)
    won = np.asarray([m.op == 'play' for m in moves])
    assert x[won, 1].min() > 0
    assert np.allclose(x[won, 2:22], 0)
    assert np.unique(x[won, 27]).size > 1
    assert np.allclose(x[won, 28], .3/5)
    assert np.allclose(describe(s, moves, lookahead=False)[won, 1], 0)


def test_no_draw_order_or_prior_hand_in_winning_afterstate():
    c = Campaign(104, round_index=16)
    env = RoundEnv.from_campaign(c)
    s = replace(env.reset(12), target=1)
    moves = candidates(s)
    all_wins = [m for m in moves if m.op == 'play']
    x = describe(s, all_wins)
    assert np.all(x == x[0])
    final = replace(s, round_id=10420)
    assert not np.any(describe(final, all_wins)[:, 1])


def test_seeded_rollout_uses_rewards_only():
    from tools.train_red_vine import episode

    pairs, won, steps, total = episode(26, None, epsilon=1.)
    repeat, won2, steps2, total2 = episode(26, None, epsilon=1.)
    assert (won, steps, total) == (won2, steps2, total2)
    assert len(pairs) == steps - 1
    for (features, target), (again, target2) in zip(pairs, repeat, strict=True):
        np.testing.assert_array_equal(features, again)
        assert target == target2 and 0 <= target <= 1.00001


@pytest.mark.parametrize('seed', range(12))
def test_policy_rollout(seed):
    agent = Policy()
    env = training_round(seed)
    s = env.reset(seed)
    for _ in range(s.hands + s.discards):
        move = agent.select(s)
        assert move.action in legal_actions(s)
        s, _, done, info = env.step(move.action)
        if move.op == 'play':
            assert info['result'].points == move.points
        if done:
            break
    assert done and info['won'] == (s.score >= s.target)
