"""Regression tests against local numeric movement data, no game process required."""

import ctypes as ct
import json
import math

import pytest

from plans.silver_city.motion import (
    GAITS,
    Catalog,
    MotionEnv,
    Settings,
    get_catalog,
    key_axes,
)
from plans.silver_city.motion._native import BUILD, LIBRARY, library
from plans.silver_city.motion.bundle import compact_data
from plans.silver_city.motion.catalog import DEFAULT_DATA
from plans.silver_city.motion.trajectory import (
    SCENARIOS,
    compare,
    read_csv,
    save_csv,
    timeline,
)


@pytest.fixture(scope="module")
def db():
    if not (DEFAULT_DATA / "characters.json").exists():
        pytest.skip("PC data is kept outside version control")
    if not (BUILD / LIBRARY).exists():
        pytest.skip("build the native motion library before testing")
    return get_catalog()


def test_layout_and_roster(db):
    assert len(db.names) == 21
    for pid, name in db.names.items():
        c = db.config(pid)
        assert db.resolve(name.lower()) == pid
        assert db.resolve(str(pid)) == pid
        assert c.modes[0].speed < c.modes[1].speed < c.modes[2].speed
        assert c.cameras[0].yaw.delay == 8
        assert c.cameras[1].yaw.delay == 2
    assert db.config("Munin").modes[1].speed == 450
    assert db.config("Morgane").modes[2].speed == 900


def test_axes():
    assert key_axes("W+D") == (1, 1)
    assert key_axes("W + S + A") == (0, -1)
    assert key_axes("") == (0, 0)
    with pytest.raises(ValueError):
        key_axes("WW")
    with pytest.raises(ValueError):
        key_axes("W+Space")


def test_portable_profiles_and_override(db, tmp_path):
    compact_data(db.source, tmp_path)
    assert Catalog(tmp_path).fingerprint == db.fingerprint
    (tmp_path / "capsules.json").write_text(json.dumps({"1504": {"radius": 36, "half_height": 88}}))
    demo = MotionEnv("Rosy", catalog=Catalog(tmp_path))
    assert demo.capsule == (36, 88, True)
    demo.switch("Lorin")
    assert demo.capsule == (42, 96, False)
    with pytest.raises(ValueError):
        demo.restore(MotionEnv().snapshot())


def test_variable_trajectory_with_velocity(db, tmp_path):
    env = MotionEnv()
    env.reset(camera_yaw=12, character_yaw=-4, position=(123, -456, 78), velocity=(100, 160))
    seq = [
        ["W", 0.025, "Run", 16, 3],
        ["A", 0.333, "Walk", 0, 0],
        ["W+D", 0.589, "Sprint", -40, 10],
    ]
    trace = list(timeline(env, seq))
    assert trace[-1]["time"] == pytest.approx(0.947)
    path = tmp_path / "variable.csv"
    save_csv(path, trace)
    _, metrics = compare(read_csv(path), MotionEnv())
    assert metrics["position_cm"]["max"] < 1e-6


def test_batch_matches_independent_agents(db):
    np = pytest.importorskip("numpy")
    from plans.silver_city.motion.training import STATE_FIELDS, MotionBatch

    rng = np.random.default_rng(433)
    batch = MotionBatch(6, "Morgane")
    people = [MotionEnv("Morgane") for _ in range(6)]
    for _ in range(40):
        controls = rng.uniform(-1, 1, size=(6, 6))
        controls[:, 2:4] *= 10
        controls[:, 4] = rng.integers(0, 3, size=6)
        controls[:, 5] = rng.integers(0, 3, size=6)
        arr = batch.step(controls)
        for actor, inputs, physical in zip(people, controls, arr, strict=True):
            state = actor.step(
                *inputs[:4], look_activity=inputs[4], gait=GAITS[int(inputs[5])], duration=0.1
            )
            values = [getattr(state, name) for name in STATE_FIELDS]
            np.testing.assert_allclose(values, physical, rtol=1e-9, atol=1e-9)


def test_three_frame_camera_cutoff(db):
    deltas = []
    for angle in [135, 135.5, 136]:
        a = MotionEnv()
        a.reset(
            camera_idle=8,
            character_yaw=angle,
            velocity=(450 * math.cos(math.radians(angle)), 450 * math.sin(math.radians(angle))),
        )
        t = math.radians(angle)
        deltas.append(
            [s.yaw_step for s in a.step(math.cos(t), math.sin(t), duration=3 / 60, record=True)]
        )
    assert deltas[0][0] > 0 and deltas[1][0] == 0 and deltas[1][1] > 0 and not any(deltas[2])


@pytest.mark.parametrize("hz", [30, 60, 120])
def test_profile_limit_and_action_continuity(db, hz):
    for pid in db.names:
        env = MotionEnv(pid, hz=hz)
        for i, gait in enumerate(GAITS):
            env.reset()
            one = env.press("W", 1, gait=gait)
            two = env.press("W", 1, gait=gait)
            cap = db.config(pid).modes[i].speed
            assert 0 < one.x < cap
            assert two.x - one.x == pytest.approx(cap, abs=1e-8)
            assert two.y == 0 and two.speed == pytest.approx(cap)
            env.reset()
            assert bytes(two) == bytes(env.press("W", 2, gait=gait))
            release = env.wait(0.6, gait=gait, record=True)
            assert all(0 <= b.speed <= a.speed for a, b in zip(release, release[1:], strict=False))
            assert release[-1].speed == 0 and release[-1].x >= two.x


def test_snapshot_and_interruption(db):
    e = MotionEnv()
    e.press("D", 9)
    snapshot = e.snapshot()
    expected = e.press("W+A", 2, gait="Sprint")
    e.reset(character="Rosy")
    e.restore(snapshot)
    assert e.character == "Munin"
    assert bytes(e.press("W+A", 2, gait="Sprint")) == bytes(expected)
    with pytest.raises(ValueError):
        MotionEnv(hz=120).restore(snapshot)
    e.reset()
    e.press("W", 1)
    e.wait(0.2)
    assert e.press("W", 1).x < MotionEnv().press("W", 2).x


def test_diagonal_analog_and_basis(db):
    a = MotionEnv()
    b = MotionEnv()
    x = a.press("W+D", 1)
    y = b.press("W", 1)
    assert x.x == pytest.approx(x.y)
    assert x.distance == pytest.approx(y.distance)
    b.reset(position=(10, -5, 25), camera_yaw=90)
    z = b.step(0.5, 0, duration=1)
    assert z.speed == pytest.approx(y.speed / 2)
    assert z.x == pytest.approx(10) and z.y > 0 and z.z == 25
    assert z.character_yaw == pytest.approx(90.0)
    d = MotionEnv(settings=Settings(deadzone=0.1))
    assert d.step(0.08, 0).speed == 0
    assert d.step(1.0, 0).speed > 0


def test_reversal_and_profile_switch(db):
    e = MotionEnv()
    e.press("W", 1)
    record = e.press("S", 0.4, record=True)
    assert record[0].vx > 0 and record[-1].vx < 0
    assert any(abs(s.vx) < 55 for s in record)
    before = e.state
    assert bytes(before) == bytes(e.switch("Morgane"))
    assert e.press("S", 0.6).speed == pytest.approx(600.0)
    assert e.switch("Lisa").speed == pytest.approx(600.0)
    assert e.press("S", 0.5).speed == pytest.approx(db.config("Lisa").modes[1].speed)


def test_angle_wrap_and_curve(db):
    e = MotionEnv()
    e.reset(camera_yaw=-179, character_yaw=179)
    assert e.step(1).character_yaw == -179
    for pid in db.names:
        for m in db.config(pid).modes:
            c = m.rotation
            for k in list(c.keys)[: int(c.count)]:
                assert library().sm_curve(ct.byref(c), k.x) == pytest.approx(k.y)
    k = db.config("Munin").cameras[0].yaw.multiplier
    assert library().sm_curve(ct.byref(k), 135.5) == pytest.approx(0.5)
    assert library().sm_curve(ct.byref(k), -170) == 0


def test_android_reference_idle_gate_and_controls(db):
    e = MotionEnv()
    s = e.press("D", 8)
    assert s.camera_yaw == 0 and s.yaw_active == 0
    s = e.press("D", 1 / 60)
    assert s.yaw_active == 1
    assert s.yaw_step == pytest.approx(0.012500002, abs=1e-7)
    assert e.step(0, 1, look_activity=1).yaw_active == 1
    s = e.mouse(-120, 10)
    assert not s.yaw_active and not s.pitch_active and s.yaw_step == 0 and s.yaw_timer == 0
    s = e.press("D", 2)
    assert not s.yaw_active
    s = e.step(0, 1, gait="Sprint")
    assert s.yaw_active == 0 and s.yaw_timer == 2.0
    assert e.step(0, 1, gait="Sprint").yaw_active
    e.reset()
    assert e.move_camera(yaw=-270, pitch=200).camera_pitch == 50
    assert e.state.camera_yaw == 90
    assert e.move_camera(pitch=-200).camera_pitch == -60


def test_active_camera_reference_trace(db):
    # 450 cm/s, actor facing +Y, fixed world bearing and a moving camera.
    e = MotionEnv()
    e.reset(character_yaw=90, camera_idle=8.0, velocity=(0, 450))
    expected = {1: 0.012500002, 30: 5.37039874, 60: 19.53914628, 120: 66.89191405, 180: 87.79940535}
    for frame in range(1, 181):
        a = math.radians(90 - e.state.camera_yaw)
        s = e.step(math.cos(a), math.sin(a))
        if frame in expected:
            assert s.camera_yaw == pytest.approx(expected[frame], abs=0.0001)
    assert s.camera_pitch == pytest.approx(-3, abs=0.2)


def test_assist_changes_trajectory(db):
    on = MotionEnv().press("D", 12)
    off = MotionEnv(settings=Settings(assist=False)).press("D", 12)
    assert on.x < -700 and on.camera_yaw != 0
    assert abs(off.x) < 1e-6 and off.camera_yaw == 0
    assert off.y > on.y
    assert not off.yaw_active


def test_partial_tick(db):
    e = MotionEnv()
    rec = e.step(1, camera_dx=50, duration=0.025, record=True)
    assert len(rec) == 2 and rec[-1].time == pytest.approx(0.025)
    assert e.state.camera_yaw == pytest.approx(50)
    e.reset()
    e.step_dt(0.025, 1, camera_dx=50)
    assert e.state.frame == 1 and e.state.camera_yaw == 50
    init = e.reset()
    for bad in (math.nan, 0, -1, math.inf):
        with pytest.raises(ValueError):
            e.step(duration=bad)
    with pytest.raises(ValueError):
        e.step(1.5)
    with pytest.raises(ValueError):
        e.step_dt(1)
    with pytest.raises(ValueError):
        e.step(0, 0, math.inf)
    assert bytes(init) == bytes(e.state)


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_csv_open_loop(db, tmp_path, scenario):
    path = tmp_path / "motion.csv"
    e = MotionEnv("Rosy")
    save_csv(path, timeline(e, SCENARIOS[scenario]["segments"]))
    series = read_csv(path)
    predicted, errors = compare(series, e)
    assert max(v["max"] for v in errors.values()) < 1e-5
    series[-2]["x"] += 100
    series[-1]["camera_yaw"] += 359.0
    check, errors = compare(series, e)
    assert check == predicted
    assert errors["position_cm"]["max"] == pytest.approx(100)
    assert errors["camera_yaw_deg"]["end"] == pytest.approx(1.0)
    series[-1]["time"] = series[-2]["time"]
    with pytest.raises(ValueError):
        compare(series, e)


def test_batch(db):
    np = pytest.importorskip("numpy")
    from plans.silver_city.motion.training import COL, MotionBatch

    b = MotionBatch(3)
    b.reset(xy=[[0, 0], [10, 0], [20, 0]], yaw=[0, 90, 180])
    a = np.array([[1, 0, 0, 0, 0, 1], [0, 1, 0, 0, 0, 2], [1, 1, 0, 0, 0, 1]], float)
    arr = b.step(a)
    assert not arr.flags.writeable
    assert arr[0, COL["x"]] == MotionEnv().step(1, duration=0.1).x
    assert arr[1, COL["x"]] < 10
    assert arr[2, COL["y"]] < 0
    s = arr.copy()
    a[-1, 0] = np.nan
    with pytest.raises(ValueError):
        b.step(a)
    assert np.array_equal(b.view(), s)
    b.reset(indices=[1])
    assert b.view()[1, COL["frame"]] == 0 and b.view()[0, COL["frame"]] == 6


def test_gymnasium(db):
    pytest.importorskip("gymnasium")
    from gymnasium.utils.env_checker import check_env

    from plans.silver_city.motion.reach import FlatReachEnv

    g = FlatReachEnv()
    check_env(g, skip_render_check=True)
    obs, info = g.reset(seed=2, options={"goal": (900, 0), "camera_yaw": 0})
    while True:
        obs, r, done, timeout, info = g.step([1, 0, 0, 0])
        if done or timeout:
            break
    assert done and not timeout and info["distance_cm"] < 45
