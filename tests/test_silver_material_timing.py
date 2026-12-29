"""Offline material clock and stage integration tests."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import material_collection as mc, material_timing as mt
from plans.silver_city.src.services.material_movement import MaterialMovement
from plans.silver_city.src.services.material_routes import Trip, Approach

POINT = mc.Point(1404009, 41030002, (1600, 0, 500), 1, 1, 1)


def events(rec):
    return [json.loads(x) for x in rec.path.read_text("utf8").splitlines()]


def test_monotonic_range_and_legs(tmp_path):
    now = [10000000000]
    rec = mt.Recorder(tmp_path, clock=lambda: now[0])
    rec.begin(POINT, 1)
    rec.target((1000, 0, 0), lambda feet: feet[0] > 700)
    for i, x in enumerate((0, 200, 710, 911, 967, 1000, 1090, 1160, 1240, 1020)):
        now[0] += 50000000
        if i in (0, 9):
            rec.mark("walk_leg_start")
        rec.sample(dict(pose=dict(feet_xyz_cm=(x,0,0))))
    assert not rec.path.exists()
    rec.flush()
    rows = events(rec)
    assert [r["ms"] for r in rows if r["event"]=="grab_range_enter"] == [150]
    assert [r["ms"] for r in rows if r["event"]=="near_goal_enter"] == [200,500]
    assert [(r["leg"],r["ms"]) for r in rows if r["event"]=="goal_35cm_enter"] == [(1,250),(2,500)]
    assert all(r["point_id"]==POINT.id and r["attempt"]==2 for r in rows[1:])
    assert [r["ms"] for r in rows] == sorted(r["ms"] for r in rows)


def test_interrupt_and_unwritable_directory_do_not_hide_original_result(tmp_path):
    assert mt.current() is None
    with pytest.raises(KeyboardInterrupt), mt.recording(tmp_path) as rec:
        rec.begin(POINT,0)
        rec.mark("grab_released")
        rec.flush()
        raise KeyboardInterrupt
    assert mt.current() is None
    assert [r["event"] for r in events(rec)]==["run_start","visit_start","grab_released","run_interrupted"]
    with mt.recording(rec.path) as failed:
        failed.mark("irrelevant")
    assert failed.failed and mt.current() is None


def test_segment_export_never_combines_legs_or_visits():
    from tools.silver_material_timing import intervals
    names = ("visit_start", "drive_start", "drive_ready", "drive_moving", "walk_brake_still",
             "drive_start", "drive_ready", "drive_forward_ack", "drive_moving", "drive_settled",
             "grab_observe", "grab_press", "visit_start", "grab_press")
    rows = [dict(event=name, ms=i*50, point_id=42, attempt=1, leg=0) for i,name in enumerate(names)]
    result = list(intervals(rows))
    assert [(r[5], r[-2]) for r in result if r[-1]=="grab_press"] == [(100, "drive_settled")]
    assert [(r[5], r[-2]) for r in result if r[-1]=="drive_moving"] == [
        (50, "drive_ready"), (50, "drive_forward_ack"), (100, "drive_ready")]


def test_segment_export_separates_blocked_pass_from_moving_leg_and_receipt():
    from tools.silver_material_timing import intervals
    names = ("visit_start", "pass_start", "pass_projection", "pass_plan", "drive_start",
             "drive_ready", "drive_error", "drive_released", "pass_released", "pass_verified",
             "visit_start", "pass_start", "pass_unavailable", "ground_start", "drive_start",
             "drive_ready", "drive_moving", "drive_error", "drive_start", "drive_ready",
             "drive_moving", "walk_brake_still", "stop_credit", "bag_verified")
    rows = [dict(event=name, ms=i*50, point_id=42, attempt=1, leg=1, final=True)
            for i,name in enumerate(names)]
    result = list(intervals(rows))
    assert [(r[3],r[5],r[-1]) for r in result if r[-1] in
            ("pass_plan","drive_error","pass_verified","pass_unavailable","stop_credit","bag_verified")] == [
        ("连续采集",100,"pass_plan"), ("连续采集",50,"drive_error"), ("连续采集",50,"pass_verified"),
        ("连续采集",50,"pass_unavailable"), ("材料终点",50,"stop_credit"), ("材料终点",100,"bag_verified")]


def test_segment_export_uses_first_recorded_zero_after_braking():
    from tools.silver_material_timing import intervals
    names = ("drive_start", "pose", "goal_35cm_enter", "goal_35cm_exit", "walk_brake",
             "pose", "pose", "pose", "walk_brake_still", "grab_press")
    rows = [dict(event=name, ms=i*50, point_id=42, attempt=1, leg=1,
                 speed_cm_s=10 if i==5 else 0) for i,name in enumerate(names)]
    rows = list(intervals(rows))
    assert [(r[-2], r[5]) for r in rows if r[-1]=="grab_press"] == [
        ("pose_zero", 150), ("walk_brake_still", 50)]


def test_capture_arrival_to_grab_including_shortcut(tmp_path,monkeypatch):
    guard = SimpleNamespace(pid=1, check_manual_keys=Mock(), check=Mock(), service={"generation": 11})
    io = SimpleNamespace(navigate=Mock())
    nav = SimpleNamespace(height=192., previous={}, visible=Mock(return_value=True),
        stand=Mock(side_effect=[(0,0,0), (1000,0,0)]))
    nav.plan = Mock(return_value=(Trip(Approach((1050,0,0),1,True), None, (), 3), None))
    def travel(trip,start):
        def drive(nav, goal, **kwargs):
            emit = kwargs["on_event"]
            emit(dict(stage="start", state=dict(pose={"feet_xyz_cm":start}, sample={"generation":9})))
            emit(dict(stage="plan"))
            mt.current().sample(dict(pose=dict(feet_xyz_cm=(1000,0,0)), stationary=True))
            emit(dict(stage="walk_end", report=dict(after={"feet_xyz_cm":(1000,0,0)}, stationary=True,
                                                  released=True,background=True,system_input=False)))
            pytest.fail("unexpected re-parking")
        io.navigate.side_effect = drive
        run.movement.ground(None,trip.goal.feet,timeout_ms=500,on_event=None)
    nav.travel = travel
    monkeypatch.setattr(mc,"MaterialNavigator", lambda *a: nav)
    run = mc.MaterialRun(io, None, guard, [POINT], {POINT.item:1}, public_host_pid=10)
    states = iter([mc.Snapshot(9,(x,0,96),{POINT.item:n},{POINT.id:s}) for x,n,s in
                   [(0,7,"A"),(1000,7,"A"),(1000,7,"A"),(1000,8,"C")]])
    monkeypatch.setattr(mc,"observe",lambda *a:next(states))
    def grab(*a):
        mt.mark("grab_press")
        return "bag_increased"
    monkeypatch.setattr(mc,"Grab",lambda *a:SimpleNamespace(run=grab))
    with mt.recording(tmp_path) as rec:
        result=mc.harvest([POINT],run.targets,run.scan,run.visit)
    assert result["complete"]
    from tools.silver_material_timing import read, export
    starts = [r for r in events(rec) if r["event"] in ("ground_start", "ground_start_state")]
    assert len(starts)==2 and starts[0]["goal"]==[1050,0,0] and starts[1]["event"]=="ground_start_state"
    rows = read(rec.path)
    export(rows, tmp_path/"timing.csv")
    markers=[r["event"] for r in rows]
    expected=["plan_ready","ground_start","ground_start_state","grab_range_enter","ground_walk_end","skip_correction",
              "travel_end","arrival_stand_confirmed","sight_validated","grab_press","bag_verified","run_end"]
    assert [m for m in markers if m in expected] == expected
    assert "walk_correction" not in markers
    assert events(rec)[-2]["gained"]==1


def test_teleport_stages_use_same_monotonic_clock(tmp_path):
    def jump(nav,pin,on_event):
        for s in ("teleport_start","teleport_submitted","teleport_landed"):
            on_event(dict(stage=s))
        return dict(ok=True,stationary=True,background=True,system_input=False)
    driver=MaterialMovement(SimpleNamespace(fast_travel=jump), SimpleNamespace(pid=1,check_manual_keys=Mock()),host_pid=10)
    with mt.recording(tmp_path) as rec:
        driver.fast_travel(None,123)
    assert [r['event'] for r in events(rec) if r.get('pin')==123]==[
        "teleport_request","teleport_start","teleport_submitted","teleport_landed","teleport_done"]


def test_worker_never_sends_release_diagnostics_to_json_pipe(monkeypatch):
    import io
    import logging
    import sys
    from desktop import worker
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys,"stdout",out)
    monkeypatch.setattr(sys,"stderr",err)
    monkeypatch.setattr(worker,"_protocol",None)
    logger = logging.getLogger("AuraFramework")
    handler = logging.StreamHandler(out)
    monkeypatch.setattr(logger, "handlers", [handler])
    worker._reserve_protocol()
    handler.emit(logging.makeLogRecord({"msg":"[RuntimeTrace] input.release_result"}))
    print("diagnostic")
    worker.send("result",complete=True)
    assert json.loads(out.getvalue())=={"type":"result","complete":True}
    assert err.getvalue().splitlines()==["[RuntimeTrace] input.release_result","diagnostic"]
