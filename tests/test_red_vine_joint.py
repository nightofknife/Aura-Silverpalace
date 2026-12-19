"""Smoke tests for the single production checkpoint and offline score reports."""
from dataclasses import replace
from unittest.mock import patch

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine import joint, market, policy
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.score import Joker
from tools.train_red_vine_joint import simulate


def test_joint_without_training_files(monkeypatch):
    c = Campaign(503, jokers=(Joker(1), Joker(2), Joker(34)), eternal=(False, True, False),
                 consumables=(Offer(3, 5), Offer(3, 7)), money=35)
    s = RoundEnv.from_campaign(c).reset(102)
    with patch.object(market.Market, "__init__", side_effect=AssertionError), \
         patch.object(policy.Policy, "__init__", side_effect=AssertionError), \
         patch.object(np, "load", wraps=np.load) as loaded:
        model = joint.JointPolicy()
        assert model.net.size == joint.SIZE
        final = replace(s, round_id=50324, target=1)
        ranked = model.hands(final)
        assert len(ranked) == 1274
        assert ranked[0][0].points == max(m.points for m,_ in ranked)
        assert len(model.inventory(c,2,s)) == 351
        c.finish_round(c.target, 2, offers=(Offer(1,23,1), Offer(1,54,4), Offer(2,3), Offer(3,4)))
        assert len(model.inventory(c,1)) == 4
        assert not any(m[0]==market.SELL and m[1]==1 for m,_ in model.inventory(c,0))
        loaded.assert_called_once_with(joint.MODEL, allow_pickle=False)


def test_bad_joint_parameters_fail_closed(tmp_path):
    with np.load(joint.MODEL, allow_pickle=False) as data:
        params = dict(data)
    params["w0"][80,0] = np.nan
    np.savez(tmp_path/"bad.npz", **params)
    with pytest.raises(ValueError):
        joint.JointPolicy(tmp_path/"bad.npz")


def test_20114_uses_the_straight_and_preserves_the_last_draw():
    from tools.refine_red_vine_joint import observations
    first, *_, last = observations()
    model = joint.JointPolicy()
    move = model.hands(first)[0][0]
    assert move.kind == 8 and move.points == 8496 and move.growth[0] == 15
    assert last.hands == 1 and last.discards == 1
    assert model(last)[0] == "discard"
    assert model(replace(last, discards=0))[0] == "play"
    assert model(replace(last, deck_count=0))[0] == "play"
    assert model(replace(last, target=last.score+1))[0] == "play"


def test_20114_resampling_preserves_visible_cards_only():
    from tools.refine_red_vine_joint import observations
    from tools.check_red_vine_focus import resample
    first = next(observations())
    a,b = resample(first,123),resample(first,456)
    assert a.state.hand == b.state.hand == first.hand
    assert a.state.deck_count == b.state.deck_count == first.deck_count
    assert dict(a.state.deck_counts) == {0:52,8:11}
    assert a.pile != b.pile


def test_campaign_scores_repeat_and_cover_all_roles():
    jobs = [(level, 300+i) for i,level in enumerate([101,203,302,403,502,601])]
    a,x = simulate(jobs, 1, joint.MODEL)
    b,y = simulate(jobs, 3, joint.MODEL)
    np.testing.assert_array_equal(a,b)
    np.testing.assert_array_equal(x,y)
    assert (x[:,0] >= x[:,1]).all() and (x[:,0] >= x[:,2]).all()
    assert (x[:,1] > 0).all()
    assert simulate(jobs, 1, joint.MODEL, reorder=False)[0][:,10].sum() == 0
