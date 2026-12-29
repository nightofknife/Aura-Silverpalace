"""Offline timing checks. The drive plant has no game process, bridge or public host."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import device_travel, material_timing
from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.drive_controller import DriveController
from test_silver_drive import Game


@pytest.fixture
def recorder(monkeypatch):
    recorder = Mock()
    monkeypatch.setattr(material_timing, "current", lambda: recorder)
    return recorder


def marks(recorder):
    return [call.args[0] for call in recorder.mark.call_args_list]


@pytest.mark.parametrize("move", [False, True])
def test_drive_uses_fresh_active_and_coast_samples_in_order(recorder, move):
    game = Game()
    game.forward_axis = True
    def policy(state, ms):
        if ms < 180 and move:
            return Drive(forward=1.)
        return None
    report = DriveController(game).run(policy, duration_ms=1500, record=False)
    expected = ["drive_start", "drive_ready"] + (["drive_forward_ack","drive_moving"] if move else [])
    assert marks(recorder) == expected + ["drive_released", "drive_settled"]
    states = [call.args[0] for call in recorder.sample.call_args_list]
    seq = [s["sample"]["seq"] for s in states]
    assert seq == sorted(set(seq))
    assert states[-1]["stationary"] and report["stationary"] and report["released"]
    assert states[-1]["pose"]["feet_xyz_cm"] == report["after"]["feet_xyz_cm"]
    if move:
        assert recorder.mark.call_args_list[3].kwargs["displacement_cm"] >= 2.
    else:
        assert not game.calls


def test_cancellation_releases_without_false_stationary_confirmation(recorder):
    game = Game()
    def cancel(*_):
        raise TargetRuntimeError("movement_interrupted", "cancelled")
    with pytest.raises(TargetRuntimeError, match="cancelled"):
        DriveController(game).run(cancel, duration_ms=1000, record=False)
    assert marks(recorder) == ["drive_start", "drive_ready", "drive_error", "drive_released"]


def test_brake_and_still_distinguish_coast_and_reset_each_leg(recorder, monkeypatch):
    class Follower:
        release = None
        window = SimpleNamespace(remaining=0.)
        line = SimpleNamespace(error=0.)
        def __init__(self, *args, **kwargs):
            pass
        def __call__(self, state, ms):
            if ms >= 50:
                self.release = dict(ms=50)
            return Drive() if ms < 200 else None
        def report(self, *_):
            return {}
    monkeypatch.setattr(device_travel, "RouteFollower", Follower)
    trip = device_travel.DeviceTravel.__new__(device_travel.DeviceTravel)
    trip.check = trip.emit = Mock()
    trip.actor, trip.walks, trip.local_avoidance = None, [], False
    path = SimpleNamespace(points_cm=[(100., 0., 0.)])
    def drive(follow, **options):
        for ms, x in [(0, 0), (50, 24), (100, 60), (150, 88), (200, 88)]:
            state = dict(pose={"feet_xyz_cm": (x, 0., 0.)}, stationary=ms >= 150,
                         support=dict(grounded=True, gait="walk"))
            follow(state, ms)
        return dict(after=state["pose"], released=True, stationary=True)
    trip.drive = drive
    for _ in range(2):
        trip.walk(path)
    assert marks(recorder) == ["walk_leg_start", "walk_brake", "walk_brake_still"] * 2
    assert recorder.mark.call_args_list[1].kwargs["gap_cm"] == 76.
    assert recorder.mark.call_args_list[2].kwargs["gap_cm"] == 12.
