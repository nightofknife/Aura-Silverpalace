"""Solo boss mechanics using synthetic poses. No game process or paid rewards."""
from dataclasses import replace
from math import sqrt

import pytest

from plans.silver_city.src.services.combat.body import melee_gap
from plans.silver_city.src.services.combat.defense import DefenseOptions, DefensePolicy, Enemy, Frame
from plans.silver_city.src.services.combat.projectiles import flight_sample
from plans.silver_city.src.services.combat.solo import SoloOptions, SoloPolicy
from plans.silver_city.src.services.combat.timeline import Pose, match_actors


CENTER = (0., 0., 96.)
PLAYER = dict(player_half_height_cm=96., player_radius_cm=42.)


def capsule(x, z=96., *, radius=170., half=180., axis=(0., 0., 1.)):
    return dict(center_cm=(x, 0., z), radius_cm=radius, half_height_cm=half, up=axis)


def pose(t, **overrides):
    return replace(Pose((-1., 0.), "unit_A_Attack_Montage", t, 1.,
                        (142., 25., 100.), (177., -15., 102.), (0., 0.), 0., None, 2400.), **overrides)


def sample(t, x=165., z=0., *, motion=None, warning="none", **options):
    enemy = Enemy(71, 420, warning, x, 1., 0., z, (x, 0.), motion)
    return replace(Frame(t, "Dun_Test", 1001, (enemy,), True, True, False, health=5100,
                         hits=0, can_attack=True, can_move=True, position=(0., 0.)), **options)


def test_blocking_surface_changes_attack_range_without_faking_centre_or_yaw():
    actor = dict(actor_id="420", position_cm=(640., 0., 96.), forward=(-1., 0., 0.),
                 capsules=[capsule(640, radius=580, half=580)])
    hero = dict(actor_id="self", position_cm=CENTER, capsules=[])
    data = dict(available=True, complete=False, actor_count=1, summon_count=90, failed=0,
                actors=[hero, actor], **PLAYER)
    frame = sample(0, 640)
    poses, _ = match_actors(data, frame.enemies, CENTER)
    assert poses[71].melee_cm == 102
    assert flight_sample(data, CENTER) is None
    attack = SoloPolicy(SoloOptions()).step(sample(0, 640, motion=poses[71]))
    assert attack.action == "attack" and attack.enemy.distance_cm == 640 and attack.enemy.bearing_deg == 0
    for change in (dict(summon_count=48), dict(failed=1), dict(actor_count=2), dict(available=False),
                   dict(actors=[hero, dict(actor, montage_notices=7)])):
        assert match_actors({**data, **change}, frame.enemies, CENTER) == ({}, None)


def test_capsule_tilt_and_height_are_part_of_reach():
    def gap(*parts):
        return melee_gap(dict(position_cm=(650., 0., 96.), capsules=list(parts)), CENTER, PLAYER)
    assert gap(capsule(650, radius=150, half=550, axis=(1., 0., 0.))) == pytest.approx(142)
    assert gap(capsule(650, radius=150, half=550, axis=(0., 0., 1.))) == pytest.approx(542)
    assert gap(capsule(650, radius=150, half=150, z=282.)) == pytest.approx(572)
    assert gap(capsule(650, z=999.)) is None
    assert gap(capsule(650, radius=45.)) is None
    assert gap(capsule(650), capsule(60, axis=(1., 1., 0.))) is None
    assert gap(capsule(650), capsule(float("nan"))) is None
    assert gap(*[capsule(60)]*33) is None


@pytest.mark.parametrize("clip", ["boss_P_Born_Inplace", "unit_P_RushBorn_Montage"])
def test_spawn_is_bounded_and_wont_mask_a_real_stall(clip):
    agent = SoloPolicy(SoloOptions())
    for t in range(0, 5000, 100):
        assert agent.step(sample(t, 875, motion=pose(t, montage=clip))) is None
    assert not agent.approaching
    assert agent.step(sample(5000, 875)).action == "approach"
    assert agent.step(sample(7000, 875)) is None and agent.stop_reason == "approach_stalled"
    agent = SoloPolicy(SoloOptions())
    assert agent.step(sample(10, 875, motion=pose(15, montage=clip))) is None
    assert agent.step(sample(15010, 875, motion=pose(40, montage=clip))).action == "approach"


def pair(a, b, **opts):
    policy = DefensePolicy(DefenseOptions(**opts))
    assert policy.step(a) is None
    return policy.step(b)


def test_overhead_attack_uses_measured_descent_and_predicted_horizontal_pass():
    up = sample(0, 480, 805, motion=pose(600, velocity=(-2100, 0), vertical_speed=70))
    down = sample(50, 375, 770, motion=pose(650, velocity=(-2100, 0), vertical_speed=-470))
    assert pair(up, down).trigger == "landing"
    assert pair(up, down, auto_dodge=False) is None
    assert pair(up, down, adaptive_defense=False) is None
    for bad in [replace(down, can_dodge=False), replace(down, can_move=False),
                replace(down, time_ms=180), replace(down, blocked="action_locked"),
                sample(50, 550, 770, motion=pose(650, velocity=(2000, 0), vertical_speed=-750)),
                sample(50, 385, 850, motion=pose(650, velocity=(-2000, 0), vertical_speed=-750))]:
        assert pair(up, bad) is None


def test_turning_vehicle_requires_real_rotation_and_acceleration():
    a = sample(0, 460, motion=pose(420, forward=(0., 1.), velocity=(0., 540.), melee_cm=285.))
    into = pose(470, forward=(-.5, sqrt(.75)), velocity=(0., 880.), melee_cm=279.)
    assert pair(a, sample(50, 490, motion=into)).trigger == "turning_charge"
    for changed in [dict(velocity=(0., 230.)), dict(melee_cm=None), dict(forward=(0., 1.))]:
        assert pair(a, sample(50, 490, motion=replace(into, **changed))) is None


def test_no_colour_melee_requires_continuity_phase_and_facing():
    a = sample(0, motion=pose(644))
    b = sample(45, motion=pose(680))
    assert pair(a, b).trigger == "melee_windup"
    for changed in [dict(forward=(1., 0.)), dict(position_ms=637), dict(position_ms=2110),
                    dict(left=None), dict(montage="unit_A_Walk")]:
        assert pair(a, sample(45, motion=pose(680, **changed))) is None
    assert pair(a, sample(45, motion=pose(680), warning="yellow")) is None
    assert pair(replace(a, level="SP_OW_Main"), replace(b, level="SP_OW_Main")) is None


def test_repeated_damage_needs_two_confirmed_ticks_and_expires():
    policy = DefensePolicy(DefenseOptions())
    assert policy.step(sample(0)) is None
    assert policy.step(sample(100, health=5000, hits=1)) is None
    assert policy.step(sample(180, health=5000, hits=1)) is None
    assert policy.step(sample(260, health=4900, hits=2)).trigger == "repeated_damage"
    assert policy.waiting_for_area
    assert policy.step(sample(360, health=4800, hits=3)) is None
    for t in range(460, 1300, 100):
        assert policy.step(sample(t, health=4800, hits=3)) is None
    assert not policy.waiting_for_area
    assert pair(sample(0), sample(120, health=5000, hits=2)) is None


def test_secondary_signal_must_match_the_current_actor_and_battle_uid():
    frame = sample(100, 640)
    actor = dict(actor_id="420", position_cm=(640., 0., 96.), forward=(-1., 0., 0.))
    hero = dict(actor_id="self", position_cm=CENTER)
    info = dict(available=True, complete=True, actors=[hero, actor], **PLAYER)
    signal = dict(uid="71", instance_id="420", mask=3, warning=0)
    for hints, expected in [([signal], 3), ([signal, signal], None), ([dict(signal, uid="99")], None),
                            ([dict(signal, instance_id="533")], None), ([dict(signal, mask=True)], None)]:
        poses, _ = match_actors(dict(info, hints=hints), frame.enemies, CENTER)
        assert poses[71].hint_mask == expected
        assert frame.enemies[0].warning == "none"


@pytest.mark.parametrize("invalid", [False, 0, 20203, "20202", 1.0])
def test_review_stage_is_not_an_arbitrary_level(invalid):
    from plans.silver_city.src.services.case_review_query import inspect
    with pytest.raises(ValueError):
        inspect(invalid)
