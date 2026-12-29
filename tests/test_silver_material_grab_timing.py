"""Pickup timing uses only the frames that the normal controller already reads."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import material_grab as grab, material_timing


SAND = SimpleNamespace(id=1404009, item=41030002, xyz=(400, 0, 250), template=1, block=1)
IDLE = grab.Frame("normal", False, 7, 1, 1, (0, 0, 96), (0, 0, 141), 0, 15, 192)
ACTIVE = replace(IDLE, mode="focus", held=True)


@pytest.fixture
def rig(monkeypatch, tmp_path):
    clock = [0.]
    rec = material_timing.Recorder(tmp_path, clock=lambda: int(clock[0]*1_000_000_000))
    rec.begin(SAND, 0)
    monkeypatch.setattr(grab, "current", lambda: rec)
    monkeypatch.setattr(grab, "monotonic", lambda: clock[0])
    monkeypatch.setattr(grab, "sleep", lambda dt: clock.__setitem__(0, clock[0]+dt))
    monkeypatch.setattr(grab.background_camera, "BackgroundCamera", Mock())
    monkeypatch.setattr(grab.background_camera, "_status", lambda _: dict(generation=1))
    guard = Mock(service=dict(generation=1), camera=True, pid=5)
    owner = grab.Grab(guard, SAND, 7)
    owner.frame = Mock()
    press = ",".join(map(str, ["normal", 0, 7, 1, 1, *IDLE.position, *IDLE.camera, 0, 15, 192]))
    owner._exchange = Mock(return_value=press)
    release = Mock(return_value=dict(ok=True, released=True, command="key_release", key="LK_Key_Mouse0"))
    monkeypatch.setattr(grab.bridge_io, "exchange", release)
    return SimpleNamespace(owner=owner, session=Mock(), release=release, rec=rec,
                           events=lambda: [r["event"] for r in rec.rows if r["event"].startswith("grab_")])


@pytest.mark.parametrize("skip", [True, False])
def test_markers_for_focus_credit_and_idle_consume_no_extra_frames(rig, skip):
    rig.owner.frame.side_effect = [IDLE if skip else replace(IDLE, yaw=40), IDLE, replace(ACTIVE, held=False),
                                   ACTIVE, replace(ACTIVE, count=8, status=3), replace(IDLE, count=8, status=3)]
    assert rig.owner.run(rig.session) == "bag_increased"
    assert rig.owner.frame.call_count == 6 and rig.owner._exchange.call_count == rig.release.call_count == 1
    assert rig.session.turn_camera.call_count == int(not skip)
    assert rig.events() == ["grab_observe", "grab_aim_start", "grab_turn_end", "grab_aim_end",
                            "grab_press", "grab_press_ack", "grab_focus", "grab_credit",
                            "grab_instance_changed", "grab_release", "grab_released", "grab_idle"]
    data = {r["event"]: r for r in rig.rec.rows}
    assert data["grab_aim_start"]["skipped"] is skip
    assert data["grab_aim_start"]["yaw_error_deg"] == (0 if skip else -40)
    assert data["grab_press_ack"]["accepted"] is True
    assert data["grab_focus"]["ms"] == 80 and data["grab_credit"]["ms"] == 120
    assert data["grab_credit"]["gained"] == 1 and data["grab_idle"]["count"] == 8


def test_late_credit_after_instance_disappears_is_timed_once(rig):
    rig.owner.frame.side_effect = [IDLE, IDLE, replace(ACTIVE, status=3), replace(IDLE, count=8, status=3)]
    assert rig.owner.run(rig.session) == "instance_changed"
    assert rig.events()[-6:] == ["grab_focus","grab_instance_changed","grab_release",
                                "grab_released","grab_credit","grab_idle"]


def test_declined_press_has_no_fake_release_or_focus(rig):
    rig.owner._exchange.return_value = "not_ready"
    rig.owner.frame.side_effect = [IDLE, IDLE, IDLE]
    assert rig.owner.run(rig.session) == "instance_not_ready"
    assert rig.events()[-3:] == ["grab_press", "grab_press_ack", "grab_idle"]
    assert rig.rec.rows[-2]["accepted"] is False
    rig.release.assert_not_called()


def test_press_error_still_releases_and_records_no_success(rig):
    rig.owner._exchange.side_effect = grab.TargetRuntimeError("input_result_unknown", "uncertain")
    with pytest.raises(grab.TargetRuntimeError, match="uncertain"):
        rig.owner.hold(IDLE)
    assert rig.events() == ["grab_press", "grab_release", "grab_released"]
    rig.release.assert_called_once()
