"""Resident host session and policy regression using only local test doubles."""
from contextlib import nullcontext
from threading import RLock
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import desktop_session as ds, live_reads, read_transport
from plans.silver_city.src.services.bridge_adapter_service import SilverCitySession
from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.read_service import Identity
from test_silver_drive import Game


@pytest.fixture
def desktop(monkeypatch):
    ident = Identity(73, 41, "test", 9)
    reader = NS(identity=ident, source=NS(desktop_pid=370), closed=False, close=Mock(), read_once=Mock())
    status = dict(ready=True, connected=True, input_capable=True, control_protocol=1, control_ready=True,
                  control_owned=False, control_faulted=False)
    probe = NS(desktop_status=Mock(return_value=status), close=Mock())
    factory = Mock(return_value=probe)
    monkeypatch.setattr(read_transport, "RegisteredReads", factory)
    monkeypatch.setattr(live_reads, "open_reads", Mock(return_value=reader))
    writer = MagicMock()
    writer.__enter__.return_value = writer
    writer.drive.return_value = writer.stop.return_value = writer.tap.return_value = {"seq": 2, "active": False}
    writer.close.return_value = {"seq": 3, "active": False}
    monkeypatch.setattr(ds, "DesktopControl", Mock(return_value=writer))
    session = SilverCitySession.__new__(SilverCitySession)
    session._lock, session._reads_lock = RLock(), RLock()
    session.target = NS(binding=NS(pid=73), operation=nullcontext, ensure_alive=Mock())
    session.ensure_ready = Mock()
    session._keys = Mock()
    session._closed = False
    session._desktop_host = session._reads = None
    session._movement_enabled = session._camera_enabled = True
    return NS(session=session, reader=reader, ident=ident, status=status, probe=probe, factory=factory,
              host=ds.DesktopHost(reader), writer=writer)


def failure(code):
    return TargetRuntimeError(code, "Synthetic failure.")


def test_only_bind_first_then_control(desktop):
    d = desktop
    assert d.session.connect_host(370) == d.status
    d.factory.assert_called_once_with(d.ident, desktop_pid=370)
    d.probe.close.assert_called_once()
    ds.DesktopControl.assert_not_called()
    with d.session.desktop_controls() as client:
        assert client is d.writer
    ds.DesktopControl.assert_called_once_with(370, 73, 41)
    d.session.press_key("F")
    d.writer.tap.assert_called_once_with("interact")
    with pytest.raises(TargetRuntimeError):
        d.session.press_key("f", 2)
    d.session._keys.return_value.press_key.assert_not_called()


@pytest.mark.parametrize("field,bad", [
    ("ready", False), ("connected", False), ("control_protocol", True), ("control_protocol", 2),
    ("control_owned", True), ("control_faulted", True), ("input_capable", False), ("control_ready", 1),
])
def test_no_silent_downgrade_on_bind_failure(desktop, field, bad):
    d = desktop
    d.status[field] = bad
    with pytest.raises(TargetRuntimeError) as err:
        d.session.connect_host(370)
    assert err.value.code == "desktop_input_unavailable"
    d.probe.close.assert_called_once()
    d.reader.close.assert_called_once()
    assert d.session._desktop_host is d.session._reads is None
    ds.DesktopControl.assert_not_called()


def test_keep_preexisting_read_subscription(desktop):
    d = desktop
    d.session._reads = d.reader
    d.status["control_ready"] = False
    with pytest.raises(TargetRuntimeError):
        d.session.connect_host(370)
    d.reader.close.assert_not_called()
    assert d.session._reads is d.reader
    d.status["control_ready"] = True
    d.session.connect_host(370)
    d.reader.closed = True
    with pytest.raises(TargetRuntimeError) as err:
        d.session.press_key("f")
    assert err.value.code == "desktop_session_changed"
    ds.DesktopControl.assert_not_called()
    d.session._keys.return_value.press_key.assert_not_called()


def test_sample_provenance_and_copy(desktop):
    d = desktop
    original = {"sample": {"age_ms": 0}, "components": ({"kind": "wall"},)}
    sample = NS(identity=d.ident, data=original, age_ms=17, value=NS(wire="payload", reason="timeout"))
    d.reader.read_once.return_value = sample
    assert d.host.motion_reply(73, 41, interaction=False, timeout_ms=88)["result"] == "payload"
    assert d.host.motion_reply(73, 41, interaction=True, timeout_ms=99)["result"] == "payload"
    assert d.host.combat_reply(73, 41)["result"] == "payload"
    scene = d.host.environment()
    assert scene["sample"]["age_ms"] == 17 and original["sample"]["age_ms"] == 0
    scene["components"][0]["kind"] = "test"
    assert original["components"][0]["kind"] == "wall"
    assert [c.args[0] for c in d.reader.read_once.call_args_list] == ["player","interaction","combat","environment"]
    sample.value.wire = None
    with pytest.raises(TargetRuntimeError) as e:
        d.host.combat_reply(73, 41)
    assert e.value.code == "desktop_invalid_sample"
    d.reader.read_once.return_value = None
    stale = d.host.environment()
    assert stale["quality"] == "stale" and stale["components"] is None
    with pytest.raises(TargetRuntimeError):
        d.host.motion_reply(73, 41, interaction=False, timeout_ms=88)


def test_connection_changed_mid_read(desktop):
    def change(*args, **kwargs):
        desktop.reader.identity = Identity(73, 42, "test", 10)
        return NS(identity=desktop.ident)
    desktop.reader.read_once.side_effect = change
    with pytest.raises(TargetRuntimeError) as e:
        desktop.host.environment()
    assert e.value.code == "desktop_session_changed"


def test_real_policy_loop_uses_only_one_writer(desktop):
    game = Game()
    game.forward_axis = False
    game.check_manual_keys = game.check
    game.desktop_host = desktop.host
    game.service = dict(game.service, control_transport="desktop_v1")
    def set_axes(right, forward, pitch, yaw, *, sprint, ttl_ms):
        assert 0 < ttl_ms <= 150 and not sprint
        game.move, game.look = (right, forward), (pitch, yaw)
        return {"seq": desktop.writer.drive.call_count + 1}
    def release():
        game.move = game.look = (0., 0.)
        return dict(active=False, seq=desktop.writer.drive.call_count+2)
    desktop.writer.drive.side_effect = set_axes
    desktop.writer.close.side_effect = release
    controller = DriveController(game)
    result = controller.run(lambda *_: Drive(forward=1, look_yaw=.2), duration_ms=250, record=False)
    assert result["stationary"] and result["released"] and game.x > 0 and not game.calls
    assert desktop.writer.drive.call_count >= 2
    desktop.writer.open.assert_called_once()
    desktop.writer.close.assert_called_once()
    assert controller.log.header["look_response"]["measured"] is False


def test_lost_drive_is_never_marked_released(desktop):
    game = Game()
    game.forward_axis = False
    game.check_manual_keys = game.check
    game.desktop_host = desktop.host
    desktop.writer.drive.side_effect = failure("input_result_unknown")
    desktop.writer.close.return_value = None
    with pytest.raises(TargetRuntimeError) as e:
        DriveController(game).run(lambda *_: Drive(forward=1), duration_ms=350, record=False)
    assert e.value.code == "input_result_unknown" and e.value.detail["input_released"] is False
    desktop.writer.drive.assert_called_once()
    assert not game.calls


def test_timed_camera_and_motion_never_resurrect_expired_hold(desktop):
    now = [0.]
    drive = ds.DesktopTimedAxes(desktop.writer, clock=lambda: now[0])
    drive.start(0, 1, 200, sprint=True)
    now[0] = .060
    drive.look(.2, -.5)
    assert desktop.writer.drive.call_args.args == (0, 1, .2, -.5)
    assert desktop.writer.drive.call_args.kwargs["ttl_ms"] <= 140
    now[0] = .20
    drive.look(.1, 0)
    assert desktop.writer.drive.call_args.args == (0., 0., .1, 0)
    assert desktop.writer.drive.call_args.kwargs["sprint"] is False
    desktop.writer.stop.assert_called_once()
    drive.stop()
    drive.stop()
    assert desktop.writer.stop.call_count == 2 and drive.stopped_at == .20


def test_late_tick_cannot_renew(desktop):
    now = [0.]
    drive = ds.DesktopTimedAxes(desktop.writer, clock=lambda: now[0])
    drive.start(0, .9, 600)
    now[0] = .151
    with pytest.raises(TargetRuntimeError) as e:
        drive.refresh()
    assert e.value.code == "drive_expired"
    drive.stop()
    desktop.writer.drive.assert_called_once()
    desktop.writer.stop.assert_called_once()


@pytest.mark.parametrize("lapse", ["drive", "tap", "stop"])
def test_timed_lost_receipt_never_resent_or_shadowed(desktop, lapse):
    drive = ds.DesktopTimedAxes(desktop.writer, clock=lambda: 1.)
    getattr(desktop.writer, lapse).side_effect = failure("input_result_unknown")
    with pytest.raises(TargetRuntimeError) as err:
        try:
            drive.start(0, 1, 500)
            if lapse == "tap":
                drive.pulse("jump")
            drive.stop()
        finally:
            drive.stop()
    assert err.value.code == "input_result_unknown" and drive.stopped_at is None
    with pytest.raises(TargetRuntimeError):
        drive.look(.1, .2)
    desktop.writer.drive.assert_called_once()
    assert desktop.writer.stop.call_count == int(lapse == "stop")
