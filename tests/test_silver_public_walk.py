"""Public movement adapter tests. No real game session or input."""
from contextlib import nullcontext
from math import dist
from threading import RLock
from types import SimpleNamespace as NS
from unittest.mock import Mock
import json
import struct

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import bridge_adapter_service as adapter
from plans.silver_city.src.services import public_host as wire, public_walk as api
from plans.silver_city.src.services import drive_input
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.forward_axis import ForwardResponse
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.ground_path import GroundPath
from plans.silver_city.src.services.motion_sampler import MotionSampler
from plans.silver_city.src.services.route_follower import RouteFollower


def test_background_typing_is_not_a_takeover(monkeypatch):
    driver = object.__new__(api.PublicWindowDrive)
    driver.pid, driver.stop, driver.scope = 888, "stop", None
    driver.target = NS(binding=NS(pid=888), hwnd=77, is_minimized=lambda: False, ensure_valid=lambda: None)
    camera = drive_input.background_camera
    monkeypatch.setattr(camera.win32gui, "GetForegroundWindow", lambda: 123)
    monkeypatch.setattr(camera.win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 999))
    monkeypatch.setattr(drive_input.win32event, "WaitForSingleObject", lambda stop, delay: 258)
    esc = drive_input.win32con.VK_ESCAPE
    keys = Mock(side_effect=lambda key: 0 if key == esc else 0x8000)
    monkeypatch.setattr(drive_input.win32api, "GetAsyncKeyState", keys)
    driver.check_manual_keys()
    keys.assert_called_once_with(esc)
    monkeypatch.setattr(camera.win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 888))
    with pytest.raises(TargetRuntimeError) as exc:
        driver.check_manual_keys()
    assert exc.value.code == "bridge_foreground_conflict"
    keys.side_effect = lambda key: 0x8000
    with pytest.raises(TargetRuntimeError, match="Manual cancellation"):
        driver.check_manual_keys()
    monkeypatch.setattr(drive_input.win32event, "WaitForSingleObject", lambda stop, delay: 0)
    with pytest.raises(TargetRuntimeError, match="Movement was stopped"):
        driver.check_manual_keys()


@pytest.mark.parametrize("target", [.35, .90])
@pytest.mark.parametrize("age, latched", [(940, False), (1169, False), (1170, True), (1640, True)])
def test_continuous_downshift_keeps_forward_across_delayed_speed_feedback(target, age, latched):
    r = ForwardResponse(continuous=True)
    v = r.apply(Drive(forward=1.), "run", 100).forward
    actual = []
    for j, gait in enumerate(("sprint", "sprint", "sprint", "sprint", "run", "walk")):
        out = r.apply(Drive(forward=target, look_yaw=.83), gait, age+100+50*j, held=v)
        assert out.look_yaw == .83 and r.requested_forward == target
        actual.append(out.forward)
        v = out.forward
    assert actual == ([.9, 1.] + [target]*4 if latched else [target]*6)
    assert r.releases == r.frames == 0


@pytest.mark.parametrize("inputs, observed", [
    ([.9, 1., .35, .35], ["sprint", "sprint", "sprint", "walk"]),
    ([.9, .35, .35], ["sprint", "run", "walk"]),
    ([.9, 0., 0.], ["sprint", "sprint", "run"]),
    ([.9, 1., 1., 1.], ["sprint"] * 4),
])
def test_actor_already_dispatching_shift_or_stop_is_not_overridden(inputs, observed):
    r = ForwardResponse(continuous=True)
    v = r.apply(Drive(forward=1.), "run", 0).forward
    for i, (want, gait) in enumerate(zip(inputs, observed)):
        v = r.apply(Drive(forward=want), gait, 1500+i*50, held=v).forward
        assert v == want


def test_continuous_walk_stop_still_uses_its_single_release():
    r = ForwardResponse(continuous=True)
    assert r.apply(Drive(), "walk", 200, held=.35).forward == .01
    assert r.apply(Drive(), "walk", 250, held=.01).forward == .01
    assert r.apply(Drive(), "walk", 300, held=.01).forward == 0.
    assert r.walk_releases == 1


def payload(t=0., x=10., speed=0., cap=450., yaw=0.):
    frame = dict(game_pid=13, scene_epoch=1, time_s=t, map="SP_OW_Main", sample_age_ms=7, sample_seq=1)
    scene = dict(map="SP_OW_Main", time_s=t, paused=False, in_combat=False)
    p = dict(feet_cm=[x, 0, 100], center_cm=[x, 0, 196], rotation_deg=[0, yaw, 0],
             body_yaw_deg=yaw, capsule_half_height_cm=96, velocity_cm_s=[speed, 0, 0],
             max_walk_speed_cm_s=cap, max_speed_cm_s=cap, walk_selected=cap == 150,
             grounded=True, walking=True, falling=False, swimming=False, flying=False, can_jump=True,
             movement_mode=6, custom_movement_mode=0, local_pawn=True, player_controlled=True,
             cursor_visible=False, move_input_ignored=False, look_input_ignored=False)
    cam = dict(location_cm=[x-200, 0, 320], rotation_deg=[-11, yaw, 0])
    return frame, [scene, p, cam]


def binding():
    return dict(control=dict(can_acquire=True, active=False, owned=False, held_actions=[]))


def test_motion_coordinates_and_gait():
    sample, rows = payload(4., cap=500., speed=227.)
    pose, flags = api.decode_motion(sample, rows)
    assert pose.feet == (10, 0, 100) and pose.location == (10, 0, 196)
    assert pose.pitch == -11 and flags["camera_xyz_cm"] == (-190, 0, 320)
    assert flags["aligned"] and flags["velocity"][0] == 227
    assert flags["walk_selected"] is False


@pytest.mark.parametrize("field, value", [("feet_cm", [10, 0, 105]), ("center_cm", [10, 0]),
                                         ("velocity_cm_s", [float("nan"), 1, 0]), ("grounded", None)])
def test_reject_bad_measurements(field, value):
    meta, rows = payload()
    rows[1][field] = value
    with pytest.raises(TargetRuntimeError):
        api.decode_motion(meta, rows)


def test_scene_time_and_age_checked():
    meta, rows = payload()
    for key, value in (("sample_age_ms", 185), ("map", "changed"), ("time_s", 3.14)):
        with pytest.raises(TargetRuntimeError):
            api.decode_motion({**meta, key: value}, rows)


def rate_caps():
    return dict(version=1, supported=True, frame_driven=True, max_abs_yaw_deg_s=120,
                max_abs_pitch_deg_s=64, max_frame_ms=50, min_lease_ms=20, max_lease_ms=150)


def forward_caps():
    return dict(version=1, supported=True, mode="continuous_forward", sprint_at=1,
                owns_sprint=True, unchanged="renew_only", min_lease_ms=20, max_lease_ms=150)


class Host:
    game_pid, pid, epoch = 13, 27, 1

    def __init__(self):
        self.info = dict(write_ready=True, control_ready=True, schema_version=wire.SCHEMA_VERSION,
                         look_rate=rate_caps(), continuous_forward=forward_caps())
        self.history = []
        self.seq = 0
        self.x = 0.
        self.now = 0.
        self.axis = 0.
        self.held = False
        self.glide = 0.
        self.glide_seconds = .55

    def read(self, *methods):
        if methods == ("input.bindings",):
            return {}, (binding(),)
        assert methods == ("scene.get", "player.get", "camera.get")
        cap = 701.003 if self.held else 150 if .01 < self.axis < .4 else 450
        self.advance(.005)
        return payload(self.now, self.x, cap if self.axis > .01 else self.glide, cap)

    def advance(self, dt):
        v = 701.003 if self.held else 450 if self.axis >= .4 else 150 if self.axis > .01 else 0.
        self.x += v * dt
        if self.glide > 0:
            old = self.glide
            self.glide = max(0., old - dt*701.003/self.glide_seconds)
            self.x += (old + self.glide) * dt / 2
        self.now += dt

    def request(self, method, params):
        self.history.append((method, params))
        if method == "session.status":
            return dict(control_active=False, control_owned=False, control_faulted=False, held_actions=[])
        if method == "control.stop":
            self.axis, self.held = 0., False
            return dict(released=True, active=False)
        self.seq += 1
        assert method in ("control.start", "control.update")
        if self.seq > 1:
            assert method == "control.update" and params["seq"] == self.seq
            assert params["control_id"] == "owner"
        if self.axis == 1. and not params["forward"] and self.glide_seconds:
            self.glide = 701.003
        self.axis = params["forward"]
        assert params["move_mode"] == "continuous_forward" and params["look_mode"] == "rate"
        self.held = self.axis == 1.
        assert "yaw" not in params and "pitch" not in params
        assert abs(params["yaw_deg_s"]) <= 120 and abs(params["pitch_deg_s"]) <= 64
        return dict(move_mode=params["move_mode"], seq=self.seq, control_id="owner", look_mode="rate",
                    active=bool(self.axis or params["yaw_deg_s"] or params["pitch_deg_s"]))


@pytest.mark.parametrize("override", [
    {"version": 2}, {"version": True}, {"supported": 1}, {"supported": False},
    {"frame_driven": False}, {"max_abs_yaw_deg_s": 100}, {"max_abs_pitch_deg_s": 60},
    {"max_abs_yaw_deg_s": float("inf")}, {"max_abs_pitch_deg_s": "64"}, {"max_frame_ms": 100},
    {"min_lease_ms": 30}, {"max_lease_ms": 120}, {"max_frame_ms": True},
])
def test_reject_damaged_rate_contract_before_write(override):
    host = Host()
    host.info["look_rate"].update(override)
    with pytest.raises(TargetRuntimeError) as e:
        api.AxisWriter(host, None)
    assert e.value.code == "input_capability_unsupported" and not host.history


def test_no_capability_probe_or_partial_look_profile():
    for value in (None, "rate", [], {}):
        assert not api._supports_look_rate({"look_rate": value})
    for k in rate_caps():
        caps = rate_caps()
        del caps[k]
        assert not api._supports_look_rate({"look_rate": caps})
    assert api._supports_look_rate({"look_rate": rate_caps()})


@pytest.mark.parametrize("override", [
    {"version": True}, {"version": 2}, {"supported": False}, {"supported": 1},
    {"mode": "axis"}, {"sprint_at": True}, {"sprint_at": .9}, {"owns_sprint": 1},
    {"unchanged": "restart"}, {"min_lease_ms": 0}, {"min_lease_ms": 21},
    {"max_lease_ms": 149}, {"max_lease_ms": float("inf")},
])
def test_reject_damaged_continuous_contract_before_write(override):
    host = Host()
    host.info["continuous_forward"].update(override)
    with pytest.raises(TargetRuntimeError) as e:
        api.AxisWriter(host, None)
    assert e.value.code == "input_capability_unsupported" and not host.history


@pytest.mark.parametrize("name", ["look_rate", "continuous_forward"])
def test_new_host_requires_complete_capabilities_even_before_first_step(name):
    host = Host()
    caps = host.info.pop(name)
    with pytest.raises(TargetRuntimeError):
        api.AxisWriter(host, None)
    for key in caps:
        host.info[name] = {k: v for k, v in caps.items() if k != key}
        with pytest.raises(TargetRuntimeError):
            api.AxisWriter(host, None)
    assert not host.history


@pytest.mark.parametrize("hz", [10, 20, 40, 60])
def test_one_continuous_lease_per_decision_without_refresh(hz):
    host = Host()
    never = Mock(side_effect=AssertionError("No mid-period forward output"))
    w = api.AxisWriter(host, None, hz=hz, check=never)
    w.open()
    steps = [(0., .83), (.35, 0.), (.35, .83), (.9, .83), (1., .84), (1., -.83),
             (.9, 0.), (.35, 0.), (.01, 0.), (0., 0.), (1., 0.)]
    for seq, (forward, yaw) in enumerate(steps, 1):
        r = w.drive(0, forward, -.25, yaw, sprint=forward == 1., ttl_ms=113)
        assert r == {"seq": seq, "active": True}
        assert host.held is (forward == 1.)
    w.close()
    assert not host.held and host.axis == 0
    assert [k for k, _ in host.history] == (
        ["control.start"] + ["control.update"] * (len(steps)-1) + ["control.stop", "session.status"])
    for (_, v), (forward, yaw) in zip(host.history, steps):
        assert v["move_mode"] == "continuous_forward" and v["look_mode"] == "rate"
        assert v["pitch_deg_s"] == -16 and v["yaw_deg_s"] == pytest.approx(yaw * 120)
        assert v["lease_ms"] == 113 and v["right"] == 0 and v["forward"] == forward
    assert w.stats["extra_updates"] == w.stats["skipped_updates"] == 0
    assert w.stats["forward_starts"] == w.stats["forward_stops"] == 2
    assert w.stats["forward_changes"] == 5 and w.stats["forward_renewals"] == 2
    assert w.stats["shift_up"] == w.stats["shift_down"] == 2
    assert w.stats["axis_updates"] == len(steps)
    never.assert_not_called()


@pytest.mark.parametrize("forward,sprint", [(1., False), (.9, True), (True, True), (-.2, False)])
def test_continuous_sprint_is_only_the_full_forward_axis(forward, sprint):
    host = Host()
    w = api.AxisWriter(host, None)
    w.open()
    with pytest.raises(TargetRuntimeError) as err:
        w.drive(0., forward, 0., 0., sprint=sprint)
    assert err.value.code == "drive_invalid" and not host.history
    w.close()


@pytest.mark.parametrize("bad_at", ["control.start", "control.update"])
@pytest.mark.parametrize("mode", [None, "axis", "unknown-result"])
def test_continuous_move_must_be_confirmed_no_replay_or_downgrade(monkeypatch, bad_at, mode):
    host = Host()
    request = host.request

    def broken(method, params):
        r = request(method, params)
        if method == bad_at:
            if mode == "unknown-result":
                raise TargetRuntimeError("input_result_unknown", "Lost receipt.")
            if mode is None:
                r.pop("move_mode")
            else:
                r["move_mode"] = mode
        return r

    monkeypatch.setattr(host, "request", broken)
    w = api.AxisWriter(host, None)
    w.open()
    if bad_at == "control.update":
        w.drive(0, .9, 0., .83)
    for _ in range(2):
        with pytest.raises(TargetRuntimeError) as err:
            w.drive(0, 1., 0., .84, sprint=True)
        assert err.value.code == "input_result_unknown"
    assert sum(k == bad_at for k, _ in host.history) == 1
    assert all(v["move_mode"] == "continuous_forward" for k, v in host.history)
    assert w.stats["shift_down"] == w.stats["shift_up"] == 0
    w.close()
    assert host.history[-1] == ("session.status", {})
    if mode == "unknown-result" and bad_at == "control.start":
        assert not any(k == "control.stop" for k, _ in host.history)
    else:
        assert host.history[-2] == ("control.stop", {"control_id": "owner"})
        assert not host.held and not host.axis


@pytest.mark.parametrize("hz", [10, 20, 40, 60])
def test_pure_rate_is_independent_of_frequency_and_does_not_refresh(hz):
    host = Host()
    never = Mock(side_effect=AssertionError("No mid-period output for a pure rate"))
    w = api.AxisWriter(host, None, hz=hz, check=never)
    w.open()
    for y, p in [(1., -.5), (0., -.5), (-1., 0.), (0., 0.)]:
        w.drive(0, 0, p, y)
    w.close()
    axes = [v for k, v in host.history if k in ("control.start", "control.update")]
    assert all(v["look_mode"] == "rate" and v["right"] == v["forward"] == 0 for v in axes)
    assert [(v["yaw_deg_s"], v["pitch_deg_s"]) for v in axes] == [
        (120, -32), (0, -32), (-120, 0), (0, 0)]
    assert w.stats["axis_updates"] == 4 and w.stats["extra_updates"] == 0
    never.assert_not_called()


@pytest.mark.parametrize("bad_at", ["control.start", "control.update"])
@pytest.mark.parametrize("mode", [None, "axis", "unknown-result"])
def test_rate_failure_no_replay_and_cleanup(monkeypatch, bad_at, mode):
    host = Host()
    request = host.request

    def broken(method, params):
        r = request(method, params)
        if method == bad_at:
            if mode == "unknown-result":
                raise TargetRuntimeError("input_result_unknown", "unconfirmed action")
            if mode is None:
                r.pop("look_mode")
            else:
                r["look_mode"] = mode
        return r

    monkeypatch.setattr(host, "request", broken)
    w = api.AxisWriter(host, None)
    w.open()
    if bad_at == "control.update":
        w.drive(0, 1., 0., .83, sprint=True)
    for _ in range(2):
        with pytest.raises(TargetRuntimeError) as exc:
            w.drive(0, 1., 0., .84, sprint=True)
        assert exc.value.code == "input_result_unknown"
    assert sum(k == bad_at for k, _ in host.history) == 1
    assert all(v["look_mode"] == "rate" for k, v in host.history if k.startswith("control."))
    assert all(k in ("control.start", "control.update") for k, _ in host.history)
    w.close()
    if bad_at == "control.start" and mode == "unknown-result":
        assert host.history[-1][0] == "session.status"
        assert all(k != "control.stop" for k, _ in host.history)
    else:
        assert host.history[-2] == ("control.stop", {"control_id": "owner"})
        assert not host.held and host.axis == 0


@pytest.mark.parametrize("uncertain", [
    {"control_owned": True}, {"control_active": True}, {"held_actions": [4]}, {"control_faulted": True},
])
def test_lost_first_rate_receipt_does_not_claim_release(monkeypatch, uncertain):
    host = Host()
    status = dict(control_owned=False, control_active=False, control_faulted=False, held_actions=[])
    status.update(uncertain)
    responses = Mock(side_effect=[TargetRuntimeError("input_result_unknown", "lost receipt"), status])
    monkeypatch.setattr(host, "request", responses)
    w = api.AxisWriter(host, None)
    w.open()
    with pytest.raises(TargetRuntimeError, match="lost receipt"):
        w.drive(0, 0., 0., .83)
    with pytest.raises(TargetRuntimeError) as err:
        w.close()
    assert err.value.code == "input_result_unknown"
    assert [call.args[0] for call in responses.call_args_list] == ["control.start", "session.status"]


@pytest.mark.parametrize("ttl", [-1, 0, 19, 151, 20., True])
def test_invalid_lease_never_moves(ttl):
    host = Host()
    writer = api.AxisWriter(host, None)
    writer.open()
    with pytest.raises(TargetRuntimeError):
        writer.drive(0., .35, 0., 0., ttl_ms=ttl)
    assert writer.close()["active"] is False and not host.history


@pytest.mark.parametrize("hz", [9, 61, 20., True])
def test_invalid_control_frequency_never_moves(hz):
    host = Host()
    with pytest.raises(ValueError):
        api.AxisWriter(host, None, hz=hz)
    assert not host.history


@pytest.mark.parametrize("key", ["epoch", "game_pid"])
def test_reader_refuses_changed_binding(key):
    host = Host()
    reader = api.HostMotionReader(host)
    reader.prepare()
    setattr(host, key, getattr(host, key) + 1)
    with pytest.raises(TargetRuntimeError) as err:
        reader.prepare()
    assert err.value.code == "motion_target_changed" and not host.history


def test_window_drive_requires_same_game_and_epoch(monkeypatch):
    host = Host()
    monkeypatch.setattr(api.background_camera, "_background", lambda *a, **k: host.game_pid)
    monkeypatch.setattr(api.PublicWindowDrive, "check_manual_keys", lambda self: None)
    session = NS(target=NS(binding=NS(pid=host.game_pid)), _camera_enabled=True)
    driver = api.PublicWindowDrive(session, None, host, 20)
    for game, epoch in [(host.game_pid + 1, host.epoch), (host.game_pid, host.epoch + 1)]:
        with pytest.raises(TargetRuntimeError) as err:
            driver.writer(game, epoch)
        assert err.value.code == "motion_target_changed"
    assert not host.history


@pytest.mark.parametrize("field", ["control_owned", "control_active", "control_faulted", "held_actions"])
def test_incomplete_neutral_receipt_never_confirms_release(monkeypatch, field):
    host = Host()
    writer = api.AxisWriter(host, None)
    writer.open()
    writer.drive(0., 1., 0., 0., sprint=True)
    original = host.request

    def incomplete(method, params):
        result = original(method, params)
        if method == "session.status":
            result.pop(field)
        return result

    monkeypatch.setattr(host, "request", incomplete)
    with pytest.raises(TargetRuntimeError) as err:
        writer.close()
    assert err.value.code == "input_result_unknown"
    assert not writer.stats["forward_stops"] and not writer.stats["shift_up"]
    assert host.history[-2:] == [("control.stop", {"control_id": "owner"}), ("session.status", {})]


def test_public_batch_does_not_mix_scenes_or_reuse_samples():
    client = wire.PublicHost(13, 27)
    client.epoch = 1
    sample, rows = payload()
    msg = dict(all_ok=True, items=[dict(ok=True, value=v) for v in rows])
    assert client._batch(sample, msg, 3) == (sample, rows)
    for meta in (sample, dict(sample, game_pid=7, sample_seq=2), dict(sample, scene_epoch=8, sample_seq=2)):
        with pytest.raises(TargetRuntimeError):
            client._batch(meta, msg, 3)
    with pytest.raises(TargetRuntimeError):
        client._batch(dict(sample, sample_seq=2), dict(msg, all_ok=False), 3)


def test_invalid_receipt_is_not_replayed(monkeypatch):
    client = wire.PublicHost(13, 27)
    pipe = client._pipe = Mock()
    bad = json.dumps(dict(id="mismatch", v=1, ok=True, value={})).encode()
    packets = iter([struct.pack("<I", len(bad)), bad])
    sends = []

    def transfer(_, data, __, *, write=False):
        if write:
            sends.append(data)
            return len(data)
        return next(packets)

    monkeypatch.setattr(wire, "_transfer", transfer)
    with pytest.raises(TargetRuntimeError) as e:
        client.request("control.start", {"forward": .9})
    assert e.value.code == "input_result_unknown" and len(sends) == 1
    pipe.Close.assert_called_once()
    assert client._pipe is None


def test_reject_wrong_pipe_server_before_first_request(monkeypatch):
    pipe = Mock()
    monkeypatch.setattr(wire.win32file, "CreateFile", Mock(return_value=pipe))
    monkeypatch.setattr(wire.win32pipe, "GetNamedPipeServerProcessId", lambda _p: 31)
    never = Mock(side_effect=AssertionError("Unexpected request"))
    monkeypatch.setattr(wire, "_transfer", never)
    with pytest.raises(TargetRuntimeError) as e:
        with wire.PublicHost(13, 27):
            pass
    assert e.value.code == "public_host_changed"
    pipe.Close.assert_called_once()
    never.assert_not_called()


def test_close_requires_observed_neutral_and_no_ownership(monkeypatch):
    host = Host()
    writer = api.AxisWriter(host, None)
    writer.open()
    writer.drive(0., .9, 0., 0.)
    answers = iter([dict(released=True, active=False),
                    dict(control_active=False, control_owned=True, control_faulted=False, held_actions=[])])
    monkeypatch.setattr(host, "request", lambda *_: next(answers))
    with pytest.raises(TargetRuntimeError) as e:
        writer.close()
    assert e.value.code == "input_result_unknown"


@pytest.mark.parametrize("glide,arrives", [(.55, True), (0., False)])
@pytest.mark.parametrize("missing", [None, "look_rate", "continuous_forward"])
def test_unmodified_follower_uses_public_host_end_to_end(monkeypatch, tmp_path, glide, arrives, missing):
    host = Host()
    if missing:
        del host.info[missing]
    monkeypatch.setattr(api, "monotonic", lambda: host.now)
    host.glide_seconds = glide
    session = adapter.SilverCitySession.__new__(adapter.SilverCitySession)
    session.target = NS(binding=NS(pid=host.game_pid), operation=nullcontext)
    session._movement_enabled = session._camera_enabled = True
    session._lock = RLock()
    session.ensure_ready = Mock()
    spy = Mock(return_value=nullcontext(host))
    monkeypatch.setattr(api, "PublicHost", spy)
    monkeypatch.setattr(api.background_camera, "_background", lambda *a, **k: host.game_pid)
    monkeypatch.setattr(api.PublicWindowDrive, "check_manual_keys", lambda self: None)
    monkeypatch.setattr(api.PublicWindowDrive, "check", lambda self: None)
    monkeypatch.setattr(adapter.background_movement, "stop_channel", lambda *_: nullcontext(None))
    monkeypatch.setattr(api, "MotionSampler", lambda reader: MotionSampler(reader, clock=lambda: host.now))
    monkeypatch.setattr(adapter, "DriveController",
                        lambda io, **kw: DriveController(io, directory=tmp_path, wait=host.advance, **kw))
    legacy = Mock(side_effect=AssertionError("Unexpected legacy input"))
    monkeypatch.setattr(adapter, "WindowDrive", legacy)
    calls = []
    original = RouteFollower.__call__

    def observe(self, state, ms):
        assert isinstance(self.actor, FixedWalker)
        calls.append(state["pose"]["feet_xyz_cm"])
        return original(self, state, ms)

    monkeypatch.setattr(RouteFollower, "__call__", observe)
    if missing:
        with pytest.raises(TargetRuntimeError) as err:
            session.follow_ground_path(GroundPath([(1650, 0, 100)]), public_host_pid=27, timeout_ms=12000)
        assert err.value.code == "input_capability_unsupported"
        assert not host.history and not calls
        spy.assert_called_once_with(13, 27)
        legacy.assert_not_called()
        return
    result = session.follow_ground_path(GroundPath([(1650, 0, 100)]), public_host_pid=27, timeout_ms=12000)
    assert len(calls) > 20 and dist(calls[0], calls[-1]) > 1200
    assert result["stationary"] and result["released"] and result["model"] == FixedWalker.name
    assert result["position_ok"] is arrives
    assert result["public_input"]["extra_updates"] == 0
    assert result["public_input"]["shift_down"] == result["public_input"]["shift_up"] == 1
    assert all(v["right"] == 0 for k, v in host.history if k in ("control.start", "control.update"))
    assert {k for k, _ in host.history} == {"control.start", "control.update", "control.stop", "session.status"}
    assert result["public_input"]["forward_renewals"] > 0
    assert result["public_input"]["axis_updates"] == result["decisions"]
    header = json.loads(next(tmp_path.glob("*.jsonl")).read_text("utf8").splitlines()[0])
    assert header["service"]["control_transport"] == "public_host_v1"
    assert header["service"]["look_mode"] == "rate"
    assert header["service"]["move_mode"] == "continuous_forward"
    assert header["sprint_mode"] == "host_continuous_forward"
    assert header["look_response"] == dict(profile="public_look_rate.v1", pitch_dps=64,
                                           yaw_dps=120, measured=False)
    spy.assert_called_once_with(13, 27)
    legacy.assert_not_called()
