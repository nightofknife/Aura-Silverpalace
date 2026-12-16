"""Offline integration and contract checks for the optional PC camera layer."""

import math
import pytest
from plans.silver_city.motion._native import BUILD, LIBRARY
from plans.silver_city.pc_motion.look import CommandEnv, detent, LEGACY_PROFILE, PROFILE
from plans.silver_city.pc_motion.markers import CommandEnv as Frozen
from plans.silver_city.pc_motion.profile import DEFAULT_PC
from plans.silver_city.src.services.drive_look import look_profile


@pytest.fixture
def env():
    if not DEFAULT_PC.is_file() or not (BUILD / LIBRARY).is_file():
        pytest.skip("needs the local PC table and FlatMotion library")
    return CommandEnv()


def test_levels():
    assert [detent(i / 100) for i in range(-100, 101)] == [
        i / 100 for i in range(-100, 101)
    ]
    assert detent(0.150000001) == 0.15
    for x in (-1.05, 1.05, 0.001, -0.131, None, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            detent(x)


@pytest.mark.parametrize("hz", [10, 15, 20, 30, 40, 50, 60])
def test_one_second_of_decisions(env, hz):
    actor = CommandEnv(control_hz=hz)
    actor.reset(camera_pitch=10)
    for _ in range(hz):
        s = actor.drive("stop", 1, -1)
    assert s.time == pytest.approx(1)
    assert s.camera_yaw == pytest.approx(120)
    assert s.camera_pitch == pytest.approx(-54)
    assert s.position == (0, 0, 0)


def test_full_rate_and_units_are_per_decision(env):
    assert env.version == "pc-look-0.3.1" and env.rate_profile == "pc_look_rate.v2"
    assert env.gain == 8 and env.control_hz == 20
    x = env.drive("run", 0.5, -0.25, dt=0.04)
    assert x.camera_yaw == pytest.approx(3)
    assert x.camera_pitch == pytest.approx(-0.8)
    assert x.control_yaw == x.camera_yaw and x.control_pitch == x.camera_pitch
    x = env.drive("run", 0, 1, dt=0.10)
    assert x.camera_yaw == pytest.approx(3)
    assert x.camera_pitch == pytest.approx(2.4)
    x = env.drive("run", -1, 0, dt=0.066)
    assert x.camera_yaw == pytest.approx(-3)
    assert x.camera_pitch == pytest.approx(2.4)
    x = env.drive("run", 0, 0)
    assert x.camera_yaw == pytest.approx(-3)
    assert x.camera_pitch == pytest.approx(2.4)
    # A physical angle in step is not a normalized command.
    x = env.step(camera_dx=2, camera_dy=-1, duration=0.05)
    assert x.camera_yaw == pytest.approx(-1)
    assert x.camera_pitch == pytest.approx(1.4)


@pytest.mark.parametrize("hz", [10, 20, 40, 60])
@pytest.mark.parametrize("profile,rate", [(PROFILE, 160), (LEGACY_PROFILE, 80)])
def test_profile_selection_and_smallest_detents(env, hz, profile, rate):
    header = dict(hz=hz, look_response=look_profile(hz, profile))
    actor = CommandEnv.from_header(header)
    assert actor.gain == rate / hz
    assert actor.rate_profile == profile
    assert actor.version == ("pc-look-0.3.1" if rate == 160 else "pc-look-0.3.0")
    assert actor.profile == CommandEnv(profile=profile, control_hz=hz).profile
    y_step, p_step = 0.0075 * rate / hz, 0.004 * rate / hz
    for y, p, yaw, pitch in [
        (0.01, 0, y_step, 0),
        (0, -0.01, y_step, -p_step),
        (-0.01, 0.01, 0, 0),
    ]:
        s = actor.drive("stop", y, p)
        assert s.camera_yaw == pytest.approx(yaw)
        assert s.camera_pitch == pytest.approx(pitch)
    with pytest.raises(ValueError):
        CommandEnv.from_header(header, profile=profile)


def test_no_ambiguous_rate_or_snapshot(env):
    assert look_profile(20) == dict(
        profile="pc_look_rate.v2", calls=15, scale=1, gain=8
    )
    v1 = dict(profile="pc_look_rate.v1", calls=7, scale=1, gain=4)
    old = CommandEnv.from_header(dict(hz=20, look_response=v1))
    assert old.profile == CommandEnv(gain=4).profile
    assert CommandEnv.from_header({}).rate_profile == "legacy"
    with pytest.raises(ValueError):
        env.restore(old.snapshot())
    with pytest.raises(ValueError):
        CommandEnv(profile=LEGACY_PROFILE, gain=4)
    with pytest.raises(ValueError):
        CommandEnv.from_header(dict(hz=20, look_response={**v1, "profile": PROFILE}))
    with pytest.raises(ValueError):
        CommandEnv(profile="unknown")
    with pytest.raises(ValueError):
        CommandEnv(gain=2)


@pytest.mark.parametrize("profile,gain", [(PROFILE, 8), (LEGACY_PROFILE, 4)])
def test_legacy_header_and_normalized_vs_scaled_equivalence(env, profile, gain):
    frozen = Frozen()
    old = CommandEnv.from_header({"hz": 20})
    header = dict(hz=20, look_response=look_profile(20, profile))
    raw = CommandEnv.from_header(header)
    scaled = CommandEnv.from_header(header, input_units="scaled")
    assert old.gain == 1 and old.version == "pc-look-0.3.0" and raw.gain == gain
    for t in range(80):
        cmd = dict(gait="run", forward=1, look_yaw=math.sin(t * 0.15), sprint=t > 50)
        dt = 0.055 if t % 2 else 0.045
        assert bytes(frozen.advance(cmd, dt)) == bytes(old.advance(cmd, dt))
        cmd["look_pitch"] = 0.1
        bigger = {**cmd, "look_yaw": cmd["look_yaw"] * gain, "look_pitch": 0.1 * gain}
        assert bytes(raw.advance(cmd, dt)) == bytes(scaled.advance(bigger, dt))
    for wrong in [None, {"gain": 4}, look_profile(40)]:
        with pytest.raises(ValueError):
            CommandEnv.from_header(dict(hz=20, look_response=wrong))
    with pytest.raises(ValueError):
        CommandEnv.from_header(header, gain=4)
    with pytest.raises(ValueError):
        env.advance(dict(look_yaw=4), 0.05)


@pytest.mark.parametrize("response", ["instant", "lagged"])
def test_circle_pitch_limits_and_wrap(env, response):
    e = CommandEnv(response=response)
    e.reset(camera_yaw=-179, camera_pitch=34)
    prev = -179
    angle = 0
    for i in range(60):
        s = e.drive("stop", -1, 1 if i < 3 else 0)
        angle += (s.camera_yaw - prev + 180) % 360 - 180
        prev = s.camera_yaw
        assert -180 <= s.camera_yaw <= 180
        assert s.camera_pitch <= 35
    s = e.wait(0.75)
    angle += (s.camera_yaw - prev + 180) % 360 - 180
    assert angle == pytest.approx(-360, abs=0.0001)
    assert s.camera_pitch == pytest.approx(35, abs=0.0001)
    e.drive("stop", 0, -1)
    assert e.wait(0.75).camera_pitch == pytest.approx(31.8, abs=0.0001)
    for _ in range(70):
        s = e.drive("stop", 0, -1)
    assert e.wait(0.75).camera_pitch == pytest.approx(-60, abs=0.0001)


def test_pending_and_remainder_survive_branching(env):
    e = CommandEnv(response="lagged")
    first = e.drive("stop", 1, -1, dt=0.01)
    assert (first.control_yaw, first.control_pitch) == (0, 0)
    seed = e.snapshot()
    s = e.drive("stop", 0, 0, dt=0.04)
    assert 0 < s.camera_yaw < s.control_yaw == 6
    assert -3.2 == s.control_pitch < s.camera_pitch < 0
    second = e.snapshot()
    tail = e.wait(0.6)
    assert tail.camera_yaw == pytest.approx(6, abs=0.0001)
    assert tail.camera_pitch == pytest.approx(-3.2, abs=0.0001)
    e.restore(seed)
    assert bytes(e.drive("stop", 0, 0, dt=0.04)) == bytes(s)
    assert e.snapshot() == second
    assert bytes(e.wait(0.6)) == bytes(tail)
    e.restore(seed)
    e.reset()
    assert e.wait(0.5).camera_yaw == 0
    with pytest.raises(ValueError):
        env.restore(seed)
    with pytest.raises(ValueError):
        Frozen().restore(seed)


@pytest.mark.parametrize("direction", [-1, 1])
def test_walk_run_and_turn_input(env, direction):
    e = CommandEnv()
    for _ in range(25):
        s = e.drive("run")
    for _ in range(10):
        s = e.drive("run", direction, 0.05)
    assert s.camera_yaw == pytest.approx(60 * direction)
    assert s.camera_pitch == pytest.approx(1.6)
    assert s.y * direction > 0 and s.vy * direction > 0 and s.x > 500
    for _ in range(5):
        s = e.drive("walk")
    assert s.gait == 0
    for _ in range(18):
        s = e.drive("sprint")
    assert s.gait == 2
    for _ in range(13):
        s = e.drive("run")
    assert s.gait == 1
    for _ in range(80):
        s = e.drive("stop")
    assert s.speed == 0


def test_validation_errors_do_not_queue_partial_look(env):
    e = CommandEnv(response="lagged")
    seed = e.snapshot()
    for x in [
        dict(look_yaw=1, forward=-2),
        dict(look_pitch=math.nan),
        dict(look_pitch=1, jump_id=2),
    ]:
        with pytest.raises(ValueError):
            e.advance(x, 0.05)
    for dt in [-1, 0, 0.251, math.inf, math.nan]:
        with pytest.raises(ValueError):
            e.drive("stop", 1, 0, dt)
    assert e.snapshot() == seed


def test_field_report_rejects_mixed_rate_profiles(env, monkeypatch):
    from plans.silver_city.pc_motion import look_field

    inputs = [
        dict(completed=True, sha256="v1", header=look_profile(20, LEGACY_PROFILE)),
        dict(completed=True, sha256="v2", header=look_profile(20)),
    ]
    monkeypatch.setattr(look_field, "read", lambda _: inputs)
    monkeypatch.setattr(
        look_field,
        "records",
        lambda _, info: [dict(hz=20, look_response=info["header"])],
    )
    monkeypatch.setattr(look_field, "diagnostics", lambda *args, **kw: {})
    with pytest.raises(ValueError, match="Separate v1 and v2"):
        look_field.report(None, None)


def test_w_release_is_not_last_active_or_camera_clear():
    from plans.silver_city.pc_motion.look_field import event_indices

    events = [
        dict(operation="down", value="w", decision=2, sent_ms=61),
        dict(operation="look", value=[0, 0], decision=4, sent_ms=162),
        dict(operation="up", value="w", decision=6, sent_ms=264),
    ]
    active = [dict(usable=True, state=dict(sample=dict(seq=i + 10))) for i in range(27)]
    decisions = [
        dict(
            kind="decision",
            decision=j + 1,
            status="accepted",
            based_on=r["state"]["sample"]["seq"],
        )
        for j, r in enumerate(active)
    ]
    assert event_indices(decisions, active, events, dict(last_W_up_ms=264)) == (1, 5, 3)
    with pytest.raises(ValueError):
        event_indices(decisions, active, events, dict(last_W_up_ms=362))


def test_gait_timing_cannot_borrow_later_cruise():
    from plans.silver_city.pc_motion.look_field import event_diagnostics

    events = [
        dict(operation="set_gait", value="run", sent_ms=10),
        dict(operation="set_gait", value="walk", sent_ms=110),
        dict(operation="set_gait", value="run", sent_ms=210),
    ]

    def row(t, v, g):
        return dict(t=t, v=v, speed=v, g=g, G=g)

    states = [
        row(0, 150, "walk"),
        row(0.05, 230, "run"),
        row(0.1, 380, "run"),
        row(0.15, 150, "walk"),
        row(0.2, 150, "walk"),
        row(0.25, 450, "run"),
        row(0.30, 450, "run"),
    ]
    transitions, latch = event_diagnostics(events, states, 0.4)
    assert latch is None
    assert [r["real_first_ms"] for r in transitions] == [40, 40, 40]
    assert [r["real_cruise_ms"] for r in transitions] == [None, 40, 40]
    assert [r["sim_cruise_ms"] for r in transitions] == [None, 40, 40]


def test_delayed_pulse_survives_independent_zero(env):
    e = CommandEnv(response="lagged")
    e.drive("stop", 1, 0.5)
    a = e.drive("stop", 0, 0.5)
    assert a.control_yaw == 6 and a.control_pitch == pytest.approx(3.2)
    b = e.drive("stop", -1, 0)
    assert b.control_yaw == pytest.approx(0)
    assert b.control_pitch == pytest.approx(3.2)
    tail = e.wait(0.8)
    assert tail.camera_pitch == pytest.approx(3.2)
    assert tail.camera_yaw == pytest.approx(0, abs=0.00001)
