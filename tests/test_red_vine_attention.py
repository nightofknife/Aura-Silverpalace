"""V3 public state, search and training/inference contract."""

from dataclasses import replace

import numpy as np
import pytest

from plans.silver_city.src.services.red_vine import joint, market
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import Offer
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.score import Card, Joker
from tools.red_vine_checkpoint import prepare
from tools.red_vine_native import arena
from tools.refine_red_vine_joint import jobs_for, observations


@pytest.fixture(scope="module")
def model():
    net = joint.JointPolicy()
    assert net.version == arena.VERSION
    return net


def test_recover_trunk_and_package(tmp_path, model):
    base = tmp_path / "base.npz"
    prepare(joint.MODEL, base, base_only=True)
    prior = joint.JointPolicy(base)
    assert prior.version == joint.V2_VERSION and prior.packed is None
    np.testing.assert_array_equal(prior.net, model.net)
    out = tmp_path / "copy.npz"
    prepare(joint.MODEL, out, search=[])
    copy = joint.JointPolicy(out)
    assert copy.search is None
    np.testing.assert_array_equal(copy.packed, model.packed)


def test_projection_retraining_round_trip_is_one_checkpoint(tmp_path):
    raw = tmp_path / "raw.npz"
    source = tmp_path / "learned.npz"
    restored = tmp_path / "restored.npz"
    prepare(joint.MODEL, raw, unfitted=True)
    assert joint.JointPolicy(raw).search is None
    prepare(raw, source, search=[6, 4, 7, 0.2, 0.2, 2], offsets=["590=.17", "4080=1.5", "4095=-.4"])
    prepare(raw, restored, layers=[(key, source) for key in ("hand-outcome", "shop-outcome", "draw")])
    one = joint.JointPolicy(source)
    two = joint.JointPolicy(restored)
    np.testing.assert_array_equal(one.search, two.search)
    np.testing.assert_array_equal(one.packed, two.packed)
    prepare(raw, source, gain=0.25 if one.gain != 0.25 else 0.5)
    with pytest.raises(ValueError, match="Incompatible"):
        prepare(raw, restored, layers=[("order", source)])


def test_diagnostic_policy_replay_keeps_recorded_prefix(model):
    from dataclasses import asdict
    from tools.audit_red_vine_replays import audit_policy

    c = Campaign(201, money=31)
    s = RoundEnv.from_campaign(c).reset(5)
    old = model.hands(s, c)[-1][0]
    c.finish_round(c.target, 2, offers=(Offer(1, 22, 1), Offer(1, 54, 1), Offer(2, 2), Offer(3, 4)))
    events = [
        dict(event="hand", rid=s.round_id, obs=asdict(s)),
        dict(event="prediction", op=old.op, slots=old.slots, kind=old.kind),
        dict(
            event="inventory",
            phase=0,
            rid=c.round_id,
            view=market._view(c, None).tolist(),
            rank=model.inventory(c, 0),
        ),
    ]
    result = audit_policy(events, model)
    assert result["missing"] == []
    assert result["decisions"] == {"cards": 1, "shop": 1}
    assert result["changed"] == {"cards": 1, "shop": 0}


def test_fit_uses_separate_episode_folds():
    from types import SimpleNamespace
    from tools.fit_red_vine_rollouts import calibrated_projection

    rng = np.random.default_rng(120)
    rows = []
    for i in range(1, 31):
        if i % 5 == 0:
            continue
        for j in range(6):
            features = rng.normal(size=8)
            features[-1] = -j
            rows.append([i, i, 0, 201, 3, j, *features, int(features[0] > 0), 0.0])
    a = SimpleNamespace(score_weight=0.0, ridge=0.005, draw_head=False, calibrate=True)
    fitted = calibrated_projection(np.array(rows), a)
    assert np.isfinite(fitted).all() and fitted[0] > 0


def test_comparison_uses_one_frozen_model_across_chunks(tmp_path, monkeypatch):
    from hashlib import sha256
    from tools import evaluate_red_vine_v3 as report

    before = tmp_path / "prior.npz"
    after = tmp_path / "current.npz"
    prepare(joint.MODEL, before, base_only=True)
    prepare(joint.MODEL, after, search=[])
    digest = sha256(after.read_bytes()).hexdigest()
    original = report.simulate
    calls = []

    def run(jobs, workers, source):
        calls.append(sha256(source.getvalue()).hexdigest())
        if calls[-1] == digest:
            # Simulate publishing a replacement during a running comparison.
            after.write_bytes(before.read_bytes())
        return original(jobs, workers, source)

    monkeypatch.setattr(report, "simulate", run)
    result = report.compare(after, before, [101, 102, 203], 271, 2, 1, 2, tmp_path / "result.json", True)
    assert len(calls) == 6 and calls[-3:] == [digest] * 3
    assert result["model"]["sha256"] == digest
    assert {k: v["games"] for k, v in result["model"]["by_role"].items()} == {"1": 4, "2": 2}
    assert (
        sum(row["net_full_clears"] for row in result["paired_by_role"].values())
        == result["paired"]["net_full_clears"]
    )


@pytest.mark.parametrize(
    "key,index,value",
    [
        ("strategy", 1800, np.nan),
        ("attention", 481, np.inf),
        ("search", 0, 1024),
        ("search", 2, 3.5),
        ("search", 3, -1),
        ("search", 5, 30),
    ],
)
def test_invalid_parameter_fails_closed(tmp_path, key, index, value):
    with np.load(joint.MODEL, allow_pickle=False) as data:
        params = dict(data)
    if key == "search":
        params["search"] = arena.search_config(params.get("search", [8, 4, 6, 0.1, 0.1, 3]))
    params[key][index] = value
    np.savez(tmp_path / "bad.npz", **params)
    with pytest.raises(ValueError):
        joint.JointPolicy(tmp_path / "bad.npz")


def test_public_decision_ignores_referee_order(model):
    campaign = Campaign(202, round_index=17, jokers=(Joker(54, mult=64), Joker(61, chips=50)))
    env = RoundEnv.from_campaign(campaign)
    env.reset(123)
    state, *_ = env.step(("discard", (0, 1)))
    assert len(state.exposed) == 2
    v = market._view(campaign, state)
    before = model.hands(state, campaign)
    campaign.deck = campaign.deck[::-1]
    env.pile.reverse()
    np.testing.assert_array_equal(v, market._view(campaign, state))
    assert before == model.hands(state, campaign)


def test_counter_tail_is_optional_and_validated(model):
    c = Campaign(201, round_index=4, jokers=(Joker(50), Joker(52), Joker(53)))
    state = RoundEnv.from_campaign(c).reset(99)
    current = replace(state, played=((10, 3), (12, 2)), previous_kind=12, marked_played=1)
    v = market._view(c, current)
    np.testing.assert_array_equal(v[:-12], market._view(c, state))
    np.testing.assert_array_equal(v[-12:], [0, 12, 1, 0, 0, 0, 0, 0, 0, 3, 0, 2])
    for view in (v, v[:-11], v[:-12]):
        assert len(arena.decide(model.packed, view, 3))
    for index, value in ((-11, 13), (-10, -1), (-1, 1.5)):
        bad = v.copy()
        bad[index] = value
        with pytest.raises(RuntimeError):
            arena.decide(model.packed, bad, 3)
    with pytest.raises(RuntimeError):
        arena.decide(model.packed, v[:-1], 3)


def test_shop_profile_uses_the_opponents_deck(model):
    def profile_gain(stage, sku, owned=()):
        c = Campaign(stage, money=30, jokers=owned)
        c.finish_round(c.target, 2, offers=(Offer(1, sku, 1), Offer(1, 51, 1), Offer(2, 1), Offer(3, 4)))
        trace = np.zeros((arena.LIMIT + 1, arena.WIDTH), np.float32)
        rows = arena.decide(model.packed, market._view(c, None), 0, gain=model.gain, trace=trace)
        i = np.flatnonzero((rows[:, 0] == market.BUY) & (rows[:, 1] == 0))[0]
        return trace[int(trace[0, 1]) + 1 + i, 4]

    assert profile_gain(201, 33) > 0
    assert profile_gain(301, 33) == 0
    assert profile_gain(301, 33, (Joker(31),)) > 0
    assert profile_gain(601, 1) == 0
    assert profile_gain(601, 3) > 0


def test_audit_standard_log_replays_visible_score_and_role_four_income():
    from tools.audit_red_vine_replays import audit
    from plans.silver_city.src.services.red_vine.score import score

    hand = tuple(Card(k, 1) for k in range(10, 2, -1))
    levels = dict.fromkeys(range(4, 13), 1)
    points = score(hand, tuple(range(5)), levels, ()).points
    state = dict(
        round_id=40101,
        hand=[dict(number=c.number, suit=c.suit) for c in hand],
        score=0,
        target=150,
        money=5,
        hands=4,
        discards=4,
        deck_count=44,
        jokers=[],
        levels=levels,
    )
    rows = [
        dict(event="navigation", action="start"),
        dict(
            event="prediction",
            op="play",
            slots=list(range(5)),
            points=points,
            kind=4,
            deck_counts=[[0, 52]],
        ),
        dict(event="decision", state=state),
        dict(event="score", delta=points),
        dict(event="round", round_id=40101, target=150, score=points, plays=1, discards=0, won=True),
        dict(event="advanced", round_id=40102, money=18),
        dict(event="seal_used", round_id=40102, sku=4, money_before=14, money_after=28),
    ]
    result = audit(rows)
    assert not result["discrepancies"] and not result["replay_errors"]
    assert result["counts"]["replayed"] == result["counts"]["settlements"] == 1
    assert result["cash_seals"] == [[40102, 14, 28]]


def test_recorded_shop_30205_does_not_buy_plain_face_bonus(model):
    c = Campaign(302, round_index=5, money=13, jokers=(Joker(28, edition=2, chips=15), Joker(9)))
    c.phase = "shop"
    c.refresh_cost = 5
    c.offers = (Offer(1, 33, 1), Offer(1, 11, 1), Offer(2, 5), Offer(3, 1))
    assert model.inventory(c, 0)[0][0][:2] != (market.BUY, 0)


def test_last_play_payouts_are_not_model_growth():
    jokers = (Joker(63), Joker(64), Joker(67), Joker(72), Joker(54, mult=80))
    c = Campaign(301, jokers=jokers)
    s = RoundEnv.from_campaign(c).reset(32)
    observed = replace(
        s,
        jokers=(
            Joker(63, mult=15),
            Joker(64, chips=60),
            Joker(67, mult=120),
            Joker(72, chips=9, mult=6),
            jokers[-1],
        ),
    )
    np.testing.assert_array_equal(market._view(c, s), market._view(c, observed))
    grown = replace(s, jokers=jokers[:-1] + (Joker(54, mult=88),))
    assert not np.array_equal(market._view(c, s), market._view(c, grown))
    assert observed.jokers[2].mult == 120


def test_audit_distinguishes_actual_upgrade_and_bad_receipt():
    from tools.audit_red_vine_replays import audit

    shop = dict(
        event="shop",
        rid=20104,
        cost=4,
        jokers=[],
        items=[[1, 1, 1, 5], [2, 1, 0, 3], [2, 2, 0, 3], [3, 4, 0, 4]],
    )
    inventory = dict(
        event="inventory",
        rid=20104,
        phase=2,
        rank=[[[7, 0, -1, 0], 1.0]],
        view=[0] * 7 + [73] + [0] * 37 + [1, 3, 4, 0, 0],
    )
    prediction = dict(event="prediction", op="play", points=2185)
    report = audit(
        [
            shop,
            shop,
            inventory,
            dict(event="hand", rid=20104, obs=dict(money=93)),
            prediction,
            dict(event="score", delta=2730, steps=["JokerGrowUP"]),
            prediction,
            dict(event="score", delta=2184, steps=[]),
        ]
    )
    assert report["cash_seals"] == [[20104, 73, 93]]
    assert report["fresh_shops"] == 1
    assert len(report["early_upgrades"]) == 1
    assert report["discrepancies"] == [["score", None, 2185, 2184]]


@pytest.mark.parametrize("role", [1, 2, 3, 4, 5, 6])
@pytest.mark.parametrize("target", [1, 10**9])
def test_all_legal_plays_and_discards_reach_the_policy(model, role, target):
    from plans.silver_city.src.services.red_vine.env import legal_actions

    level = 100 * role + 1
    c = Campaign(level, round_index=len(joint.ROOMS[level].targets))
    s = replace(RoundEnv.from_campaign(c).reset(815), hands=1, target=target)
    ranked = model.hands(s, c)
    assert {move.action for move, _ in ranked} == set(legal_actions(s))
    assert all(np.isfinite(value) and value > -1e8 for _, value in ranked)
    assert not any(move.op == "discard" for move, _ in model.hands(replace(s, discards=0), c))


@pytest.mark.parametrize("target", [1, 10**9])
def test_last_hand_choice_changes_with_network_weights(model, target):
    # Deliberately counterproductive checkpoints expose any hidden veto.
    c = Campaign(201, round_index=22, jokers=(Joker(41),))
    state = replace(RoundEnv.from_campaign(c).reset(1), hands=1, discards=1, target=target)
    v = market._view(c, state)
    ops = []
    for weight in (-100.0, 100.0):
        packed = model.packed.copy()
        packed[len(model.net) + 553] = weight
        rows = arena.decide(packed, v, 3, gain=model.gain)
        ops.append(int(rows[rows[:, 4].argmax(), 0]))
    assert ops == [8, 9]


def test_refresh_uses_affordability_and_model_scores(model):
    c = Campaign(203, round_index=10, money=30)
    c.refresh_cost = 15
    c.offers = (None, None, None, None)
    for value, op in ((-100, market.PASS), (100, market.REFRESH)):
        packed = model.packed.copy()
        packed[len(model.net) + 584] = value
        rows = arena.decide(packed, market._view(c, None), 0, gain=model.gain)
        assert set(rows[:, 0]) == {market.PASS, market.REFRESH}
        assert rows[rows[:, 4].argmax(), 0] == op
    c.money = 14
    assert [a[0] for a, _ in model.inventory(c, 0)] == [market.PASS]


def test_all_seal_targets_scored_including_no_use(model):
    c = Campaign(201, money=14, consumables=(Offer(3, 8),))
    state = RoundEnv.from_campaign(c).reset(1)
    rows = model.inventory(c, 2, state)
    masks = {a[3] for a, value in rows if a[0] == market.USE and np.isfinite(value) and value > -1e8}
    assert masks == {mask for mask in range(256) if 1 <= mask.bit_count() <= 3}
    assert any(a[0] == market.PASS for a, _ in rows)


def test_sale_and_replacement_are_choices_even_with_space(model):
    c = Campaign(203, round_index=9, money=33, jokers=(Joker(31), Joker(22)), eternal=(True, False))
    c.offers = (Offer(1, 54, 1), None, None, None)
    moves = {a for a, _ in model.inventory(c, 0)}
    assert (market.BUY, 0, -1, 0) in moves
    assert (market.REPLACE, 0, 1, 0) in moves
    assert (market.SELL, 1, -1, 0) in moves
    assert (market.REPLACE, 0, 0, 0) not in moves
    assert (market.SELL, 0, -1, 0) not in moves


def test_draw_observations_are_numeric_features_for_every_discard(model):
    c = Campaign(203, round_index=4)
    state = RoundEnv.from_campaign(c).reset(123)
    view = market._view(c, state)
    features = arena.draw_features(view, 6)
    assert features.shape == (256, 10)
    np.testing.assert_array_equal(features, arena.draw_features(view, 6))
    weights = model.packed.copy()
    start = len(model.net) + 590
    weights[start : start + 10] = 0
    original = arena.decide(weights, view, 3, gain=model.gain)
    coefficient = np.linspace(-0.15, 0.15, 10, dtype=np.float32)
    weights[start : start + 10] = coefficient
    adjusted = arena.decide(weights, view, 3, gain=model.gain, search=[6, 0, 6, 0, 0, 1])
    expected = {}
    for row in original:
        op, mask = int(row[0]), int(row[3])
        expected[op, mask] = row[7] + (13 * float(features[mask] @ coefficient) if op == 9 else 0)
    shifted = max(expected.values())
    assert len(expected) == len(adjusted) == 436
    for row in adjusted:
        assert row[7] == pytest.approx(expected[int(row[0]), int(row[3])] - shifted, abs=2e-5)


def test_offline_replay_accepts_low_scoring_legal_action(model):
    c = Campaign(203, round_index=24)
    state = RoundEnv.from_campaign(c).reset(11)
    view = market._view(c, state)
    rows = arena.decide(model.packed, view, 3, gain=model.gain)
    jobs = jobs_for([203], 2, 7821)
    s, _, _ = arena.run(model.packed, jobs, 1, root=view, phase=3, gain=model.gain, choice=len(rows) - 1)
    assert np.all(s[:, 12] == 24)
    with pytest.raises(RuntimeError, match="replay action"):
        arena.run(model.packed, jobs, 1, root=view, phase=3, gain=model.gain, choice=len(rows))


def test_short_turn_training_affects_only_the_six_slot_deck(model):
    neutral = model.packed.copy()
    modified = neutral.copy()
    start = len(model.net) + 500
    modified[start : start + 52] += 1
    for role in range(1, 7):
        c = Campaign(role * 100 + 1, money=23)
        c.finish_round(
            c.target,
            2,
            discards_left=c.discards,
            offers=(Offer(1, 23, 1), Offer(1, 54, 4), Offer(2, 3), Offer(3, 4)),
        )
        view = market._view(c, None)
        a = arena.decide(neutral, view, 0, gain=model.gain)
        b = arena.decide(modified, view, 0, gain=model.gain)
        assert np.array_equal(a, b) == (role != 2)


@pytest.mark.parametrize("phase", [0, 3])
def test_rollout_statistics_cannot_override_the_actor(model, phase):
    state = next(observations())
    c = Campaign(201, round_index=14, jokers=state.jokers, money=30)
    c.offers = (Offer(1, 51, 1), Offer(1, 54, 1), Offer(2, 1), Offer(3, 4))
    v = market._view(c, state if phase == 3 else None)
    weights = model.packed.copy()
    start = len(model.net) + (4080 if phase == 3 else 4088)
    weights[start : start + 8] = 0
    cfg = [8, 4, 7, 0, 0, 2]
    features = np.zeros((arena.MAX_ACTIONS, 8), np.float32)
    plain = arena.decide(weights, v, phase, gain=model.gain)
    measured = arena.decide(weights, v, phase, gain=model.gain, search=cfg, projection=features)
    np.testing.assert_array_equal(plain, measured)
    assert np.any(features[:, :6])
    # Only a learned projection may alter relative scores.
    coef = np.arange(1, 9, dtype=np.float32) * 0.1
    weights[start : start + 8] = coef
    output = arena.decide(weights, v, phase, gain=model.gain, search=cfg)
    n = min(len(output), arena.MAX_ACTIONS)
    np.testing.assert_allclose(output[:n, 4], plain[:n, 4] + features[:n] @ coef, atol=2e-5)
    np.testing.assert_array_equal(plain[:, :4], output[:, :4])


def test_resample_known_hand_is_repeatable(model):
    c = Campaign(201, round_index=22, jokers=(Joker(61, chips=80),))
    state = RoundEnv.from_campaign(c).reset(552)
    v = market._view(c, state)
    jobs = jobs_for([201], 4, 1250)
    d = arena.decide(model.packed, v, 3, gain=model.gain)
    choice = int(d[:, 4].argmax())
    kwargs = dict(root=v, phase=3, choice=choice, gain=model.gain)
    s, x, _ = arena.run(model.packed, jobs, 1, **kwargs)
    t, y, _ = arena.run(model.packed, jobs, 3, **kwargs)
    np.testing.assert_array_equal(s, t)
    np.testing.assert_array_equal(x, y)
    assert np.all(s[:, 12] == 22)
    with pytest.raises((RuntimeError, ValueError)):
        arena.run(model.packed, jobs_for([101], 1, 1250), 1, **kwargs)


def test_search_labels_do_not_change_play(model):
    jobs = jobs_for([101, 201], 1, 8742)
    cfg = [2, 2, 3, 0, 0, 0.5, 0.015, 0.02, 1, 0.3, 2]
    a, x, _ = arena.run(model.packed, jobs, 1, gain=model.gain, search=cfg)
    b, y, rows = arena.run(model.packed, jobs, 2, gain=model.gain, search=cfg, quota=4, key=3)
    np.testing.assert_array_equal(a[:, :13], b[:, :13])
    np.testing.assert_array_equal(x, y)
    headers = rows[:, :, 0][rows[:, :, 0, 0] > 0]
    assert len(headers) and (a[:, 13] > 0).all()
    assert np.all(headers[np.arange(len(headers)), 14 + headers[:, 38].astype(int)] == 0)
    assert np.all((headers[:, 14:38] > -50).sum(1) >= 2)


def test_torch_matches_deployed_actor_and_critics(model):
    torch = pytest.importorskip("torch")
    from tools.train_red_vine_attention import PolicyValue

    net = PolicyValue()
    with np.load(joint.MODEL, allow_pickle=False) as data:
        net.restore(data["attention"])
        np.testing.assert_array_equal(net.export(), data["attention"])
    c = Campaign(
        201, jokers=(Joker(33, edition=3), Joker(61, chips=50)), money=27, consumables=(Offer(3, 4),)
    )
    state = RoundEnv.from_campaign(c).reset(93)
    view = market._view(c, state)
    c.finish_round(c.target, 2, offers=(Offer(1, 23, 1), Offer(1, 54, 4), Offer(2, 3), Offer(3, 4)))
    shop = market._view(c, None)
    for phase, v in enumerate([shop, shop, view, view]):
        trace = np.zeros((arena.LIMIT + 1, arena.WIDTH), np.float32)
        ranked = arena.decide(model.packed, v, phase, gain=model.gain, trace=trace)
        length, start = trace[0, :2].astype(int)
        with torch.no_grad():
            raw, risk, value = net(
                torch.from_numpy(trace[None, 1 : length + 1]), torch.from_numpy(trace[None, 0])
            )
        prior = ranked[: length - start, 7]
        expected = prior + model.gain * (raw[0, start:].numpy() - prior)
        np.testing.assert_allclose(ranked[: length - start, 4], expected, rtol=1e-5, atol=2e-5)
        np.testing.assert_allclose(ranked[0, 8:], [risk.item(), value.item()], atol=2e-5)
