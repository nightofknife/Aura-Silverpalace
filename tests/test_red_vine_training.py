"""Whole-policy reproducibility, credit assignment and legal action coverage."""
from hashlib import sha256

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer
from plans.silver_city.src.services.red_vine.market import Market, MODEL
from plans.silver_city.src.services.red_vine.policy import MODEL as PLAY_MODEL
from tools.red_vine_native.runtime import ACTOR, SIZE, VERSION, play_net, rollout, runtime
from tools.evaluate_red_vine_campaign import evaluate


@pytest.fixture(scope="module")
def net():
    try:
        runtime()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))
    return play_net()


def test_training_uses_sampled_rewards_and_does_not_modify_the_player(net):
    actor = np.zeros(SIZE, np.float32)
    prior = net.copy()
    jobs = [(203, 134+i) for i in range(8)]
    stats, gradient = rollout(net, actor, jobs, 1, 1)
    again, g2 = rollout(net, actor, jobs, 2, 1)
    assert np.array_equal(stats, again)
    np.testing.assert_allclose(gradient, g2, atol=1e-8)
    assert np.any(gradient[:ACTOR]) and np.any(gradient[ACTOR:])
    assert np.array_equal(prior, net)
    assert not np.any(actor)
    assert np.all(stats[:, 13] > 0)
    _, terminal = rollout(net, actor, jobs, 2, 13)
    assert np.any(terminal[:ACTOR]) and not np.any(terminal[ACTOR:])


def test_public_policy_shares_model_between_referees(net):
    report = evaluate([101, 203, 402, 503], 8978399, 2, 2, independent=True, native=True)
    assert report["overall"]["attempts"] == 8
    assert report["market_sha256"] == sha256(MODEL.read_bytes()).hexdigest()
    assert report["overall"]["errors"] == 0
    assert all(r["rounds"] == r["cleared"] + int(r["status"] == "lost") for r in report["samples"])
    again = evaluate([101, 203, 402, 503], 8978399, 2, 1, independent=True, native=True)
    assert report == again


def test_role_heads_route_by_starting_character(net, tmp_path):
    heads = np.zeros((6, SIZE), dtype=np.float32)
    for i in range(6):
        heads[i, 201+i] = 1.
    path = tmp_path / "actors.npz"
    np.savez_compressed(path, weights=heads, algorithm="reinforce", version=VERSION,
                        play_sha256=sha256(PLAY_MODEL.read_bytes()).hexdigest())
    agent = Market(path)
    for i in range(6):
        c = Campaign(101 + i*100, money=10)
        offers = tuple(Offer(1, 1+(i+k)%6, 1) for k in (1, 2, 0, 3))
        c.finish_round(c.target, 1, discards_left=1, offers=offers)
        assert agent._choose(c, 0)[:2] == (2, 2)
    with pytest.raises(ValueError):
        rollout(net, heads, [(101, 3)], 1, 1)
    with pytest.raises(ValueError):
        rollout(net, heads, [(999, 2)], 1, 0)


def test_bad_weights_abort_before_inference(net):
    bad = np.zeros(SIZE, dtype=np.float32)
    bad[0] = np.nan
    with pytest.raises(ValueError):
        rollout(net, bad, [(101, 5)], 1, False)
