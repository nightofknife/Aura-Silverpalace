"""Offline tests. Integration checks require the matching locally exported PC tables."""

import math

import pytest

from plans.silver_city.motion import MotionEnv
from plans.silver_city.motion._native import BUILD, LIBRARY
from plans.silver_city.pc_motion.posture import PostureEnv, default_table
from plans.silver_city.pc_motion.profile import DEFAULT_PC
from plans.silver_city.pc_motion.validate_posture import delta, logs, stats


@pytest.fixture(scope="module")
def table():
    if not DEFAULT_PC.is_file() or not (BUILD / LIBRARY).is_file():
        pytest.skip("requires local PC data and native FlatMotion")
    return default_table()


def test_wrapping_and_paired_errors():
    assert delta(-359) == 1
    assert delta(181) == -179
    r = stats(
        [
            dict(
                episode=(i - 1) // 2,
                base_cm=9,
                kinematic_cm=2,
                posture_cm=i,
                base_yaw=1,
                posture_yaw=2,
            )
            for i in range(1, 21)
        ]
    )
    assert r["episodes"] == 10 and r["improved"] == 8
    assert r["posture_cm"]["p95"] == 19


def test_mismatched_log_fails_before_loading(tmp_path):
    p = tmp_path / "profile.json"
    p.write_text('{"meta":{"package":"a.zip","sha256":"wrong"}}')
    (tmp_path / "a.zip").write_bytes(b"not a log")
    with pytest.raises(ValueError, match="fingerprint"):
        list(logs(p, None, None, ["test"]))


@pytest.mark.parametrize("foot", ["LU", "RU"])
def test_stop_state_and_branch(table, foot):
    e = PostureEnv(foot=foot)
    e.reset(velocity=(450, 0), position=(1, 2, 3))
    t = e.wait(3, record=True)
    assert t[0].phase == "Stop" and t[0].clip == "RunStop" + foot
    assert t[-1].phase == "Idle" and t[-1].speed == 0
    assert 65 < t[-1].x < 180 and t[-1].position[1:] == (2, 3)
    assert e.wait(0.1).position == t[-1].position


def test_snapshot_and_native_unchanged(table):
    a = PostureEnv()
    a.reset(character_yaw=90)
    assert a.press("W", 0.1).clip == "RunTurnStart90L"
    snap = a.snapshot()
    first = a.press("W", 0.6)
    a.wait(0.4)
    a.restore(snap)
    assert bytes(a.press("W", 0.6)) == bytes(first)
    with pytest.raises(ValueError):
        PostureEnv(foot="LU").restore(snap)
    assert MotionEnv().press("W", 1).x == pytest.approx(404.268889, abs=0.01)


def test_turn_and_switch(table):
    a = PostureEnv()
    a.press("W", 1.5)
    assert a.press("S", 0.2).clip == "RunPivot"
    assert a.press("S", 0.35).vx < 0
    a.switch("Susan")
    assert a.character == "Susan" and a.phase.name == "Moving"
    a.reset()
    a.press("W", 1.6)
    assert a.press("D", 0.05).phase == "Moving"


def test_transport_stop_and_short_step(table):
    a, b = PostureEnv(), PostureEnv(transport="axis")
    assert a.press("W", 2).speed > 400
    assert b.press("W", 2).speed == pytest.approx(240.439)
    b.reset()
    b.step(0.95, 0, gait="Walk", duration=0.05)
    assert 75 < b.wait(3, gait="Walk").x < 150
    with pytest.raises(ValueError):
        b.transport = "unknown"


def test_all_characters_step_and_rest(table):
    for pid in table.reference.roles:
        a = PostureEnv(pid)
        for gait in ("Walk", "Run", "Sprint"):
            a.reset(position=(123.0, -45.0, 96.0), camera_yaw=-90)
            steps = a.press("W", 0.75, gait=gait, record=True)
            assert len(steps) == 45
            final = a.wait(4, gait=gait)
            assert final.z == 96 and final.speed == 0
            assert math.isfinite(final.distance) and final.distance > 0
            assert final.phase == "Idle"


def test_reject_mismatched_mesh(tmp_path, table):
    from plans.silver_city.pc_motion.world import payload

    (tmp_path / "navigation-index.json").write_text(
        '{"map_id":"SP_OW_Main","map_version":"1.0.0.25"}'
    )
    with pytest.raises(ValueError, match="Version"):
        payload(tmp_path)


def test_command_gait_and_clipped_turn(table):
    from plans.silver_city.pc_motion.command import CommandEnv

    e = CommandEnv()
    e.press("W", 1.3)
    assert e.step(forward=1, gait="Walk").gait == 1
    assert e.step(forward=1, gait="Walk", duration=0.14).gait == 0
    turn = e.step(forward=-1, gait="Walk", duration=0.8)
    assert turn.clip.startswith("WalkPivot")
    checkpoint = e.snapshot()
    # New observed cap need not end a pivot in progress.
    f = e.advance({"forward": -1, "gait": "run"}, 0.15)
    assert f.clip == turn.clip and f.gait == 1
    e.restore(checkpoint)
    assert bytes(e.advance({"forward": -1, "gait": "run"}, 0.15)) == bytes(f)
    assert e.step(-1, gait="Run", duration=2.5).phase == "Moving"


def test_command_camera_once_and_validation(table):
    from plans.silver_city.pc_motion.command import CommandEnv

    e = CommandEnv()
    s = e.advance(dict(forward=1, gait="run", look_yaw=-1), 0.0500004)
    assert s.camera_yaw == pytest.approx(-0.75)
    assert s.frame == 3
    for cmd in ({"jump_id": 0}, {"look_pitch": 1}, {"gait": "bad"}):
        with pytest.raises(ValueError):
            e.advance(cmd, 0.05)
    for dt in (0, float("nan"), 0.26):
        with pytest.raises(ValueError):
            e.advance({}, dt)
    with pytest.raises(ValueError):
        e.restore(PostureEnv().snapshot())


def test_command_pivot_tap_and_future_independence(table):
    from plans.silver_city.pc_motion.command import CommandEnv

    e = CommandEnv()
    e.reset(character_yaw=-170)
    e.press("W", 0.15)
    assert e.wait(0.05).phase == "Start"
    s = e.wait(3.5)
    assert s.phase == "Idle" and not s.moving
    e.reset()
    e.press("W", 1.3)
    e.wait(0.15)
    v = e.press("S", 0.2)
    assert v.clip == "RunPivot"
    assert e.wait(3.5).phase == "Idle"


def test_cadence_marker_and_snapshots(table):
    from plans.silver_city.pc_motion.cadence import CommandEnv
    from plans.silver_city.pc_motion.command import CommandEnv as Previous

    old = Previous()
    e = CommandEnv()
    assert e.version == "pc-command-0.2.1"
    assert old.version == "pc-command-0.2.0"
    e.reset(character_yaw=175)
    e.press("W", 0.85)
    e.press("D", 0.5)
    seed = e.snapshot()
    end = e.wait(3.5)
    assert end.phase == "Idle" and end.speed == 0.0
    e.restore(seed)
    assert bytes(e.wait(3.5)) == bytes(end)
    with pytest.raises(ValueError):
        e.restore(old.snapshot())
    with pytest.raises(ValueError):
        old.restore(seed)


def test_sprint_wait_depends_on_prior_motion(table):
    from plans.silver_city.pc_motion.cadence import CommandEnv

    cold = CommandEnv()
    rolling = CommandEnv()
    rolling.press("W", 1.3)
    command = {"forward": 1, "gait": "run", "sprint": True}
    for _ in range(5):
        x = cold.advance(command, 0.05)
        y = rolling.advance(command, 0.05)
    assert x.gait == 1 and y.gait == 2
    # Releasing the request during sprint start does not instantly drop the cap.
    assert rolling.press("W", 0.15).gait == 2
    assert rolling.press("W", 0.60).gait == 1
    assert rolling.wait(3.5).speed == 0.0


def test_walking_stride_clock_restarts(table):
    from plans.silver_city.pc_motion.cadence import CommandEnv

    a = CommandEnv()
    a.reset(character_yaw=-173, gait="Walk")
    a.press("W", 1.6, gait="Walk")
    a.wait(3.5, gait="Walk")
    a.reset()
    b = CommandEnv()
    for actor in (a, b):
        actor.press("W", 1.3)
        actor.press("A", 0.8)
    assert bytes(a.wait(3.5)) == bytes(b.wait(3.5))


def test_restart_uses_forward_start_after_stop_gate(table):
    from plans.silver_city.pc_motion.continuity import CommandEnv
    from plans.silver_city.pc_motion.cadence import CommandEnv as Previous

    a = CommandEnv()
    assert a.version == "pc-command-0.2.2"
    a.reset(character_yaw=179)
    a.press("W", 67 / 60)
    a.wait(0.05)
    held = a.snapshot()
    assert a.press("W", 0.05).phase == "Stop"
    renewed = a.press("W", 0.05)
    assert renewed.clip == "RunStart" and 195 < renewed.speed < 235
    a.restore(held)
    assert bytes(a.press("W", 0.1)) == bytes(renewed)
    a.restore(held)
    assert a.press("S", 0.1).clip == "RunPivot"
    with pytest.raises(ValueError):
        a.restore(Previous().snapshot())
    with pytest.raises(ValueError):
        Previous().restore(a.snapshot())


@pytest.mark.parametrize("angle", [-179.999, 179.999])
def test_turn_start_translation_pairs_with_prior_heading(table, angle):
    from plans.silver_city.pc_motion.continuity import CommandEnv

    a = CommandEnv()
    a.reset(character_yaw=angle)
    s = a.press("W", 0.4)
    assert s.clip.startswith("RunTurnStart180")
    assert s.x > 65 and abs(s.y) < 0.25
    assert abs(s.character_yaw) < 0.1


def test_pivot_branch_and_redirect_keep_clock(table):
    from plans.silver_city.pc_motion.continuity import CommandEnv

    e = CommandEnv()
    e.press("W", 1)
    first = e.press("S+D", 0.2)
    assert first.clip == "RunPivot" and first.character_yaw < 0
    e.press("S+D", 0.15)
    mid = e.press("W", 0.1)
    assert mid.clip == "RunPivot" and mid.clip_time > 0.38
    snapshot = e.snapshot()
    end = e.press("W", 0.8)
    s = e.wait(3.5)
    assert end.clip == "RunPivot" and s.phase == "Idle"
    e.restore(snapshot)
    e.press("W", 0.8)
    assert bytes(e.wait(3.5)) == bytes(s)


def test_gait_request_does_not_discard_walk_pivot(table):
    from plans.silver_city.pc_motion.continuity import CommandEnv

    e = CommandEnv()
    e.reset(character_yaw=-179)
    e.press("W", 1.46)
    e.press("W", 1, gait="Walk")
    turn = e.press("S", 0.2, gait="Walk")
    assert turn.clip == "WalkPivot" and turn.clip_time < 0.35
    held = e.press("S", 1.25, gait="Run")
    assert held.gait == 1 and held.clip == "WalkPivot" and held.speed < 180
    e.reset()
    assert bytes(e.press("W", 0.5)) == bytes(CommandEnv().press("W", 0.5))


@pytest.mark.parametrize(
    ("run", "walk", "back", "push"),
    [(0.96, 0.92, 0.27, 0.865), (1.23, 0.79, 0.43, 0.805), (1.1, 0.8, 0.3, 0.90)],
)
def test_redirected_walk_pivot_cannot_slide_back_after_reorientation(
    table, run, walk, back, push
):
    from plans.silver_city.pc_motion.markers import CommandEnv

    e = CommandEnv()
    e.reset(character_yaw=179.96)
    e.press("W", run)
    e.press("W", walk, gait="Walk")
    e.press("S", back, gait="Walk")
    e.press("S", push)
    e.press("W", 0.32)
    snap = e.snapshot()
    path = e.press("W", 0.48, record=True)
    assert path[-1].x > path[0].x + 42
    # RunPivot itself has a short backwards braking lobe around 0.32 s.
    # A redirected WalkPivot must follow the new heading throughout.
    assert all(
        f.vx > 0
        for f in path
        if f.clip.startswith("WalkPivot")
        and abs(f.character_yaw) < 15
        and f.speed >= 10
    )
    assert all(f.vx > 0 for f in path[-18:])
    e.restore(snap)
    assert bytes(e.press("W", 0.48)) == bytes(path[-1])
    assert e.wait(3.5).speed == 0


def test_brake_marker_rounding_is_stable_around_sample_boundary(table):
    from plans.silver_city.pc_motion.markers import CommandEnv

    model = CommandEnv()
    assert model.version == "pc-command-0.2.3"
    results = []
    for dt in (0.5995, 0.60, 0.6005):
        model.reset(character_yaw=179.9)
        model.press("W", 0.966)
        model.wait(0.2)
        q = model.press("W", dt)
        assert q.clip == "RunStart"
        results.append(model.wait(3.5).x - q.x)
    assert min(results) > 145 and max(results) - min(results) < 5


def test_marker_snapshots_version_and_restart(table):
    from plans.silver_city.pc_motion.markers import CommandEnv
    from plans.silver_city.pc_motion.continuity import CommandEnv as Earlier

    e = CommandEnv()
    e.press("W", 1.2)
    e.press("W", 0.9, gait="Walk")
    x = e.snapshot()
    with pytest.raises(ValueError):
        Earlier().restore(x)
    e.restore(x)
    e.reset()
    assert e.snapshot() == CommandEnv().snapshot()


def test_replay_never_uses_observations_after_reset(table):
    from plans.silver_city.pc_motion.markers import CommandEnv
    from plans.silver_city.pc_motion.validation import replay

    def frame(ms, x):
        return dict(
            usable=True,
            state=dict(
                sample=dict(ms=ms),
                pose=dict(feet_xyz_cm=[x, 0, 0], yaw=0, pitch=0, character_yaw=0),
                velocity=dict(xyz_cm_s=[0, 0, 0]),
                support=dict(gait="run"),
            ),
        )

    observations = [frame(ms, ms / 5) for ms in (0, 50, 100, 150)]
    actions = [dict(forward=1, right=0, gait="run", look_yaw=0.2)] * 3
    model = CommandEnv()
    actual, score = replay(model, observations, actions, [0.05, 0.3], [180, 2])
    for sample in observations[1:]:
        sample["state"]["pose"].update(
            feet_xyz_cm=[9000, -125, 50], yaw=120, character_yaw=-25
        )
        sample["state"]["support"]["gait"] = "walk"
    dynamics = []
    other, worse = replay(
        model, observations, actions, [0.05, 0.3], [9000, -235], ticks=dynamics
    )
    assert [bytes(x) for x in actual] == [bytes(x) for x in other]
    assert worse["final_cm"] > score["final_cm"] + 8000
    assert worse["settled_full_cm"] > score["settled_full_cm"] + 8000
    assert dynamics[-1].time == pytest.approx(3.65)
    assert dynamics[-1].speed == 0


def test_replay_skips_duplicate_input_and_rejects_double_application():
    from plans.silver_city.pc_motion.validation import extract

    def frame(seq, duplicate=False):
        return dict(
            kind="frame",
            phase="active",
            usable=True,
            state=dict(sample=dict(seq=seq, duplicate=duplicate)),
        )

    edge = dict(kind="decision", status="accepted", based_on=8, command={"forward": 1})
    rows = [frame(8), edge, frame(8, True), frame(9)]
    frames, coast, cmd = extract(rows)
    assert len(frames) == 2 and not coast and cmd == [edge["command"]]
    with pytest.raises(ValueError):
        extract(rows + [edge])


def test_record_input_is_hash_pinned(tmp_path):
    from plans.silver_city.pc_motion.validation import records

    eid = "f" * 32
    (tmp_path / (eid + ".jsonl")).write_text("changed capture", encoding="utf-8")
    with pytest.raises(ValueError, match="Fingerprint mismatch"):
        records(tmp_path, dict(episode=eid, sha256="0" * 64))
    with pytest.raises(ValueError, match="Invalid episode"):
        records(tmp_path, dict(episode="../outside", sha256="0" * 64))


def test_release_window_is_a_pure_branch(table):
    from plans.silver_city.pc_motion.markers import CommandEnv
    from plans.silver_city.pc_motion.sensitivity import release_window

    e = CommandEnv()
    e.reset(character_yaw=170)
    e.press("W", 1.2)
    e.press("S", 0.8)
    snapshot = e.snapshot()
    cmd = dict(forward=-1, gait="run")
    forecasts = release_window(e, cmd, 0.05)
    assert e.snapshot() == snapshot
    assert [a.frames for a in forecasts] == [-1, 0, 1]
    assert forecasts[1].position == e.advance(cmd, 0.05).position
    assert forecasts[1].settled == e.wait(3.5).position
    e.restore(snapshot)
    assert [a.frames for a in release_window(e, cmd, 0.01)] == [0, 1]
    with pytest.raises(ValueError):
        release_window(e, dict(gait="unsupported"), 0.05)
    assert e.snapshot() == snapshot
