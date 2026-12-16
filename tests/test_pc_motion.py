"""Offline checks only. The fixtures intentionally do not establish client parity."""

import csv
import json

import pytest

from plans.silver_city.motion import MotionEnv
from plans.silver_city.motion.trajectory import save_csv, timeline
from plans.silver_city.pc_motion import VIEW_NAMES, PCReference
from plans.silver_city.pc_motion.batch import batch
from plans.silver_city.pc_motion.capture import PCRecorder
from plans.silver_city.pc_motion.evaluate import evaluate, lag_update, samples, wrap
from plans.silver_city.pc_motion.experiments import tables, validate
from plans.silver_city.pc_motion.profile import DEFAULT_PC
from plans.silver_city.pc_motion.velocity import (
    clip_table,
    read_curves,
    sample,
    timing_table,
    transition_table,
)


@pytest.fixture(scope="module")
def ref():
    if not DEFAULT_PC.exists():
        pytest.skip("PC data is local only")
    return PCReference()


def test_windows_static(ref):
    d = ref.data
    assert d["platform"] == "WindowsClient" and d["source_version"] == "pc-1.0.0.28"
    assert len(ref.roles) == 21 and d["validation"]["param_fields"] == 945
    cameras, locomotion = tables(ref)
    assert len(cameras) == 168 and len(locomotion) == 63
    assert not any(s["dedicated_capsule_override"] for s in locomotion)
    assert {r["rot_lag_default"] for r in cameras} == {30}
    assert {r["rot_lag_mobile"] for r in cameras} == {50}
    assert all(r["mobile_override"] and r["lag_enabled"] for r in cameras)
    for pid in ref.roles:
        for view in VIEW_NAMES:
            expected = (
                [-50, 20]
                if view in ("observe", "close")
                else [-45, 50]
                if view.startswith("strafe")
                else [-60, 35]
            )
            assert ref.camera(pid, view)["PitchLimit"] == expected
    assert ref.data["input"]["features"]["PlayerSprint"]["HoldToLatchTime"] == pytest.approx(1.17)
    assert ref.data["input"]["features"]["PlayerWalk"]["Mode"].endswith("PressToggle")
    assert len(validate(ref)) == 63
    assert MotionEnv().move_camera(pitch=100, duration=0.5).camera_pitch == 50
    assert ref.env().move_camera(pitch=100, duration=0.5).camera_pitch == 35
    with pytest.raises(ValueError):
        ref.env("Munin", view="does_not_exist")


def test_motion_sources(ref):
    curves = read_curves(ref)
    assert len(curves) == 632 and sum(len(x) for v in curves.values() for x in v.values()) == 151192
    assert len(clip_table(ref, curves)) == 441
    schedule = {r["name"]: r for r in timing_table(ref)}
    assert len(schedule) == 21
    assert schedule["Cynthia"]["run_start_schedule_s"] == pytest.approx(1 / 3)
    assert schedule["Susan"]["run_start_schedule_s"] == pytest.approx(82 / 60)
    assert schedule["Munin"]["run_start_schedule_s"] == pytest.approx(59 / 60)
    assert all(
        r["keyboard_run_to_walk_override_s"] is None and r["gamepad_run_to_walk_override_s"] == 0.25
        for r in schedule.values()
    )
    table = transition_table(ref)
    assert len(table) == 20
    assert {s["destination"] for s in table if s["origin"] == "PS.Idle"} == {
        "PS.Start",
        "PS.Moving",
    }
    assert any("!SPFC_IsIgnoreStart" in s["conditions"] for s in table)
    assert sample([[0, 10], [1, 15]], 0.25) == 11.25
    assert sample([[0, 10], [1, 15]], 2) is None
    assert sample([[0, 10], [1, 15]], 1) == 15


@pytest.mark.parametrize(
    ("field", "value"),
    [("platform", "Android"), ("kernel_fingerprint", "wrong"), ("source_version", "pc-0")],
)
def test_incorrect_profile(ref, tmp_path, field, value):
    file = tmp_path / "bad.json"
    file.write_text(json.dumps({**ref.data, field: value}), encoding="utf8")
    with pytest.raises(ValueError):
        PCReference(file)


def pose(x=0, angle=0, z=96):
    return dict(
        character_location={"X": x, "Y": 0, "Z": z},
        camera_rotation=[0, angle, 0],
        character_rotation={"Yaw": 0},
        feet_location=[x, 0, z - 96],
    )


def action(f=0):
    return dict(gait="Run", forward=f, right=0, look_activity=0, camera_dx=0, camera_dy=0)


def recorder(path, source="fixture", build="1.0.0.28"):
    return PCRecorder(path, build=build, source=source, character="Munin")


def test_capture_shape_and_failures(tmp_path):
    path = tmp_path / "frames.csv"
    with recorder(path) as w:
        w.record(22, 3.4, pose=pose(), keys="", focused=True)
        for args in (
            dict(focused=2),
            dict(action=action(2)),
            dict(keys=["F8"]),
            dict(vx=2),
            dict(wrong=1),
        ):
            with pytest.raises(ValueError):
                w.record(23, 3.6, pose=pose(), **args)
        with pytest.raises(ValueError):
            w.record(22, 3.6, pose=pose())
        with pytest.raises(ValueError):
            w.record(23, 3.4, pose=pose())
        with pytest.raises(ValueError):
            w.record(23, 3.6, pose=pose(float("nan")))
        w.record(23, 3.5, pose=pose(1, 179), keys="W+Shift", action=action(1), focused=True)
    with pytest.raises(FileExistsError), recorder(path):
        pass
    data = samples(path)
    assert data[0]["time"] == 0
    assert data[1]["time"] == pytest.approx(0.1) and data[1]["w"] == 1 and data[1]["shift"] == 1
    assert data[1]["camera_yaw"] == 179 and data[1]["feet_z"] == 0


def test_keyboard_only(ref, tmp_path):
    path = tmp_path / "keys.csv"
    with recorder(path) as w:
        for i in range(26):
            w.record(
                i,
                i / 10,
                pose=pose(min(200, i * 10) + (2 if i > 20 else 0)),
                keys="W" if 0 < i <= 20 else "",
                focused=True,
            )
    out = evaluate(path, tmp_path / "scores", reference=ref)
    assert not out["paired_pc_candidate"] and "open_loop" not in out and "pose_only" in out["flags"]
    metrics = out["raw_keyboard_segment"]
    assert metrics["displacement_1s_cm"] == 100 and metrics["displacement_2s_cm"] == 200
    assert metrics["release_extra_cm"] == 2 and metrics["stationary_after_ms"] == pytest.approx(200)
    assert out["origin_above_feet_cm"]["median"] == 96


def test_replay_variable_dt(ref, tmp_path):
    path = tmp_path / "trace.csv"
    env = ref.env("Munin")
    with recorder(path) as w:
        w.record(0, 0, pose=env.state.as_dict(), focused=True)
        t = 0
        for i in range(1, 171):
            dt = (0.01, 0.02, 0.016, 0.024)[i % 4]
            t += dt
            u = action(1 if i <= 130 else 0)
            s = env.step_dt(dt, **u)
            w.record(i, t, pose=s.as_dict(), action=u, focused=True)
    out = evaluate(path, tmp_path / "report", reference=ref)
    assert not out["paired_pc_candidate"] and out["flags"] == ["not_declared_pc"]
    assert out["open_loop"]["position_cm"]["max"] < 1e-6
    assert out["predicted_input_segment"]["displacement_2s_cm"] == pytest.approx(
        out["observed_input_segment"]["displacement_2s_cm"]
    )
    assert len((tmp_path / "report/residuals.csv").read_text().splitlines()) == 172
    predicted = tmp_path / "report/predicted.csv"
    assert samples(predicted)[0]["source"] == "simulation"
    with pytest.raises(ValueError):
        evaluate(predicted, predicted.parent, reference=ref)


def test_synthetic_never_pc(ref, tmp_path):
    path = tmp_path / "export.csv"
    save_csv(path, timeline(ref.env(), [("W", 1, "Run", 0, 0)]))
    out = evaluate(path, tmp_path / "report", reference=ref)
    assert out["source"] == "simulation" and not out["paired_pc_candidate"]


def test_control_vs_view(ref, tmp_path):
    path = tmp_path / "lag.csv"
    with recorder(path) as w:
        y = 170.0
        for i in range(90):
            control = wrap(170 + i * 1.7)
            if i:
                y = lag_update(y, control - 1.7, control, 1 / 60, 30)
            w.record(
                i, i / 60, pose=pose(angle=y), control_yaw=control, control_pitch=0, action=action()
            )
    out = evaluate(path, tmp_path / "a", reference=ref)
    diag = out["rotation_lag_diagnostics"]
    assert diag["status"] == "diagnostic_only" and len(diag["candidates"]) == 7
    best = diag["candidates"][0]
    assert best["coefficient"] == 30 and best["algorithm"] == "exponential"
    assert best["yaw_error_deg"]["max"] < 1e-8 and "control_open_loop" in out


@pytest.mark.parametrize(
    "flag",
    [
        "nonconsecutive_frames",
        "unusable_dt",
        "focus_lost",
        "vertical_motion",
        "outside_profile_pitch",
    ],
)
def test_suspicious_segment(ref, tmp_path, flag):
    path = tmp_path / "invalid.csv"
    with recorder(path) as w:
        w.record(1, 0, pose=pose(), focused=True)
        p = pose(z=130 if flag == "vertical_motion" else 96)
        if flag == "outside_profile_pitch":
            p["camera_rotation"][0] = 40
        w.record(
            3 if flag == "nonconsecutive_frames" else 2,
            0.4 if flag == "unusable_dt" else 0.05,
            pose=p,
            focused=flag != "focus_lost",
            action=action(1),
        )
    r = evaluate(path, tmp_path / "r", reference=ref)
    assert flag in r["flags"] and "open_loop" not in r and not r["paired_pc_candidate"]


def test_batch_with_bad_input(tmp_path, ref):
    folder = tmp_path / "data"
    folder.mkdir()
    s = batch(folder, tmp_path / "out", reference=ref)
    assert s["status"] == "no_paired_pc_data" and s["files"] == 0
    (folder / "bad.csv").write_text("broken\n")
    with recorder(folder / "fixture.csv") as w:
        w.record(0, 0.0, pose=pose(), focused=True)
        w.record(1, 0.02, pose=pose(1), focused=True, action=action(1))
    s = batch(folder, tmp_path / "out", reference=ref)
    assert s["invalid_files"] == 1 and s["paired_pc_candidates"] == 0 and s["files"] == 2
    with (tmp_path / "out/summary.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2 and rows[0]["error"] and rows[1]["flags"] == "not_declared_pc"


def test_frame_timing(ref):
    from plans.silver_city.pc_motion.experiments import frame_pacing

    rows = frame_pacing(ref)
    assert len(rows) == 63 and all(r["source"] == "simulation" for r in rows)
    selected = {r["pattern"]: r for r in rows if r["name"] == "Munin"}
    assert len(selected) == 3
    assert all((r["dt1_ms"] + r["dt2_ms"]) == pytest.approx(1000 / 30) for r in rows)
    assert selected["even"]["predicted_w_1s_cm"] == pytest.approx(404.268889)
    assert selected["short-long"]["predicted_release_cm"] == pytest.approx(5.4380444)
    assert selected["long-short"]["predicted_release_cm"] == pytest.approx(3.9364444)


def test_directed_segments_and_build(tmp_path, ref):
    path = tmp_path / "switch.csv"
    with recorder(path, build="1.0.0.17") as rec:
        rec.record(0, 0.0, pose=pose())
        for i in range(1, 21):
            rec.record(i, i / 10, pose=pose(5 * i), action=action(1 if i <= 10 else -1))
    r = evaluate(path, tmp_path / "r", reference=ref)
    assert r["observed_input_segment"]["termination"] == "change"
    assert r["observed_input_segment"]["displacement_1s_cm"] == 50
    assert "displacement_2s_cm" not in r["observed_input_segment"]
    assert "different_client_build" in r["flags"]
    assert not r["paired_pc_candidate"]
