"""Ground traffic can yield before the first input. No real host or wall clock."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.desktop_session import DesktopDriveInputs
from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.drive_recording import DriveLog
from plans.silver_city.src.services.drive_schedule import ObservationSlots


def _ground(*, transport="public_host_v1", observe=True, check_keys=None):
    clock = SimpleNamespace(ms=0)
    packets = []
    writer = Mock(sent=False)

    def drive(right, forward, pitch, yaw, *, sprint, ttl_ms):
        writer.sent = True
        packets.append((right, forward, pitch, yaw, ttl_ms))
        return {"seq": len(packets)}

    writer.drive.side_effect = drive
    service = dict(generation=3, control_transport=transport, move_mode="continuous_forward")
    io = SimpleNamespace(pid=42, service=service, camera=True, forward_axis=True,
                         sampler=SimpleNamespace(now_ms=lambda: clock.ms),
                         desktop_host=SimpleNamespace(writer=lambda *_: writer), check_manual_keys=check_keys or Mock())
    controller = DriveController(io, observation_slots=ObservationSlots() if observe else None)
    controller.started = 0
    controller.log = DriveLog(controller.now, hz=20, duration_ms=2000, service=service,
                              record=False, forward_axis=True)
    controller.inputs = DesktopDriveInputs(io, controller.log)
    controller.inputs.start(2000)

    def step(ms, **command):
        clock.ms = ms
        controller.inputs.check()
        state = dict(sample=dict(ms=ms), support=dict(gait="run"), control=dict(can_look=True),
                     command=dict(forward=controller.inputs.snapshot()["forward"]))
        controller._apply(state, Drive(seq=ms, **command))

    return step, packets


@pytest.mark.parametrize("command, axes", [
    (dict(look_yaw=.25), (0., 0., 0., .25)),
    (dict(look_pitch=-.15), (0., 0., -.15, 0.)),
    (dict(forward=.9), (0., .9, 0., 0.)),
])
def test_first_turn_or_stride_starts_lease_and_neutral_still_releases(command, axes):
    step, packets = _ground()
    for ms in range(0, 500, 50):
        step(ms)
    assert packets == []
    step(500, **command)
    assert packets == [(*axes, 150)]
    step(550)
    assert packets[-1] == (0., 0., 0., 0., 150)
    assert len(packets) == 2
    with pytest.raises(TargetRuntimeError) as exc:
        step(701, **command)
    assert exc.value.code == "drive_expired"
    assert len(packets) == 2


@pytest.mark.parametrize("transport, observe", [
    ("public_host_v1", False),
    ("desktop_v1", True),
    ("desktop_v1", False),
])
def test_other_drives_keep_their_initial_neutral_packet(transport, observe):
    step, packets = _ground(transport=transport, observe=observe)
    step(0)
    assert packets == [(0., 0., 0., 0., 150)]


def test_waiting_for_lane_still_honors_manual_cancellation():
    check = Mock()
    step, packets = _ground(check_keys=check)
    step(0)
    check.side_effect = TargetRuntimeError("movement_interrupted", "Manual cancellation.")
    with pytest.raises(TargetRuntimeError) as exc:
        step(50)
    assert exc.value.code == "movement_interrupted"
    assert packets == []
