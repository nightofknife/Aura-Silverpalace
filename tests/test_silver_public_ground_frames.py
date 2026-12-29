"""No PC host required. Verify the mixed packet and delivery to the real decoders."""
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.drive_schedule import ObservationSlots, next_forward_read
from plans.silver_city.src.services.local_traffic import LocalTraffic
from plans.silver_city.src.services.public_ground_frames import GroundFrames
from plans.silver_city.src.services.public_traffic import PublicTrafficReader, SceneDecoder
from plans.silver_city.src.services.public_walk import HostMotionReader
from test_silver_public_walk import payload
from test_silver_public_traffic import _packet


def fake():
    return Mock(game_pid=13, pid=56, epoch=1, info={"schema_version":"2026-12-29.33"})


def joint(i=0):
    meta, parts = payload(t=10+i*.1)
    meta["sample_seq"] = i+1
    parts[1].update(oid="player", capsule_radius_cm=42.)
    parts.append(_packet(i)[1][-1])
    return meta, parts


def test_controller_and_observer_get_same_tick_but_never_repeat_motion():
    drive, traffic = fake(), fake()
    now = [10.]
    shots = GroundFrames(traffic, clock=lambda: now[0])
    drive.read.return_value = payload(t=10.05)
    traffic.request.side_effect = [joint(), joint(1)]
    reader = HostMotionReader(drive)
    io = SimpleNamespace(sampler=SimpleNamespace(reader=reader,now_ms=lambda:0),
                         service=dict(control_transport="public_host_v1"))
    DriveController(io, observation_slots=ObservationSlots(frames=shots))
    assert reader.read()[1]["clock_s"] == 10.
    assert shots.read_period(50.) == 50.
    start, meta, rows = shots.take()
    assert start == 10. and meta["time_s"] == rows[0]["time_s"] == 10.
    assert len(rows) == 3 and rows[2]["scope"] == "collision_box"
    now[0] += .05
    assert reader.read()[1]["clock_s"] == 10.05
    assert shots.read_period(50.) == 40.
    now[0] += .041
    assert reader.read()[1]["clock_s"] == 10.1
    assert shots.take()[1]["sample_seq"] == 2
    assert shots.sent == 2 and not shots.skipped
    drive.read.assert_called_once_with("scene.get","player.get","camera.get")
    for call in traffic.request.call_args_list:
        name, opts = call.args
        assert name=="data.batch"
        assert [item["method"] for item in opts["items"]]==[
            "scene.get","player.get","camera.get","collision.nearby"]
        assert opts["items"][-1]["args"]==dict(radius_cm=2500, max_dz_cm=1000, limit=64)
    assert next_forward_read(50., 99., shots.read_period(50.), duplicate=False) == 100.
    assert next_forward_read(50., 120., 40., duplicate=False) == 120.
    assert next_forward_read(50., 50., 40., duplicate=True) == 60.


def test_consumer_never_blocks_producer_and_never_replays_old_collision():
    drive, traffic = fake(), fake()
    traffic.request.side_effect = [joint(), joint(1)]
    shots = GroundFrames(traffic,clock=iter([1.,1.1]).__next__)
    shots.read(drive)
    shots.read(drive)
    assert shots.skipped == 1 and shots.take()[1]["sample_seq"] == 2
    rows = []
    thread=Thread(target=lambda:rows.append(shots.take()),daemon=True)
    thread.start()
    ObservationSlots(frames=shots).close()
    thread.join(timeout=1.)
    assert not thread.is_alive() and rows==[None]
    with pytest.raises(TargetRuntimeError,match="stopped"):
        shots.read(drive)


@pytest.mark.parametrize("field", ["game_pid","pid","epoch","schema"])
def test_no_read_when_sessions_changed(field):
    drive, traffic = fake(), fake()
    if field=="schema":
        drive.info["schema_version"]="unrelated"
    else:
        setattr(drive,field,9)
    with pytest.raises(TargetRuntimeError,match="differ"):
        GroundFrames(traffic).read(drive)
    traffic.request.assert_not_called()
    drive.read.assert_not_called()


def test_failed_batch_cannot_be_replayed_as_a_motion_only_read():
    drive, traffic = fake(), fake()
    traffic.request.side_effect=TargetRuntimeError("public_host_unavailable","bad sample")
    shots = GroundFrames(traffic)
    with pytest.raises(TargetRuntimeError,match="bad sample"):
        shots.read(drive)
    assert shots.sent == 0
    drive.read.assert_not_called()
    traffic.request.assert_called_once()


def test_observer_rejects_stale_and_incomplete_packets(monkeypatch):
    reader = PublicTrafficReader(13,56,1)
    reader.decoder = SceneDecoder(13,1)
    meta,parts = joint()
    monkeypatch.setattr("plans.silver_city.src.services.public_traffic.monotonic",lambda: 1.16)
    assert reader.received(1.,meta,[parts[0],parts[1],parts[3]])["issues"] == ["delayed_sample"]
    meta,parts = joint(1)
    parts[3]["complete"]=False
    assert reader.received(1.15,meta,[parts[0],parts[1],parts[3]])["issues"] == ["truncated"]


def test_real_worker_decodes_shared_frame_and_exits_without_a_second_read():
    drive, traffic = fake(), fake()
    traffic.request.return_value = joint()
    reader=PublicTrafficReader(13,56,1)
    reader.decoder=SceneDecoder(13,1)
    reader.read=Mock(side_effect=AssertionError("second read"))
    worker=LocalTraffic.__new__(LocalTraffic)
    worker.reader=reader
    worker._public=True
    worker._narrow_until=worker._failure=worker._rejection=None
    worker._done=Event()
    worker.frames=0
    worker.clock=lambda:0.
    worker.predictor=SimpleNamespace(last=[])
    samples=[]
    updated=Event()
    def update(scene, started):
        samples.append(scene)
        updated.set()
    worker._update=update
    shots=GroundFrames(traffic)
    worker.slots=ObservationSlots(frames=shots)
    thread=Thread(target=worker._run, daemon=True)
    thread.start()
    try:
        shots.read(drive)
        assert updated.wait(2.)
    finally:
        worker.slots.close()
        thread.join(timeout=2.)
    assert not thread.is_alive() and worker._failure is None
    assert samples[0]["quality"]=="ready" and samples[0]["game_s"]==10.
    reader.read.assert_not_called()


def test_combined_schedule_keeps_lease_and_reports_failure_without_replay(monkeypatch):
    from plans.silver_city.src.services import drive_controller as dc
    from plans.silver_city.src.services.drive_command import Drive

    now, starts, commands = [0.], [], []
    shots = GroundFrames(fake(), clock=lambda: now[0]/1000)
    sampler = SimpleNamespace(reader=SimpleNamespace(), now_ms=lambda: now[0])
    io = SimpleNamespace(sampler=sampler, forward_axis=True, check=lambda: None,
                         service={"control_transport":"public_host_v1"})
    controller = DriveController(io, wait=lambda dt: now.__setitem__(0,now[0]+dt*1000),
                                 observation_slots=ObservationSlots(frames=shots))
    controller.period = 50.
    controller.log = SimpleNamespace(decide=lambda *a,**kw: 1)
    controller._timing = Mock()
    inputs = Mock(released=True)
    inputs.snapshot.return_value = {"keys_since_ms":{}}
    def submit(cmd, *, until_ms, **kwargs):
        commands.append(until_ms)
        now[0] += 4
        if len(commands)==3:
            raise TargetRuntimeError("drive_expired","late")
    inputs.apply.side_effect = submit
    monkeypatch.setattr(dc, "DriveInputs",lambda *_:inputs)

    def sample(_phase):
        starts.append(now[0])
        shots.last_combined = len(starts)%2==1
        now[0] += 20
        return dict(sample=dict(ms=now[0]-10), pose=dict(feet_xyz_cm=(10, 5, 8)),
                    support=dict(gait="run"), control={}, command=dict(direction_active=False,forward=0.))
    controller._sample = sample
    with pytest.raises(TargetRuntimeError,match="late"):
        controller._control(lambda *args:Drive(forward=.9),1000)
    assert starts == pytest.approx([0.,50.,90.])
    assert commands == pytest.approx([160.,210.,250.])
    error, = [call.kwargs for call in controller._timing.mark.call_args_list if call.args[0]=="drive_error"]
    assert error["stage"]=="apply" and error["cycle"]["apply_ms"]==4
    assert error["previous"]["read_ms"]==20 and error["previous"]["wait_ms"]==16
    inputs.stop.assert_called_once()
