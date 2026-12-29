"""Transport choice and neutral confirmations, with no PC process or input."""
from contextlib import nullcontext
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import bridge_adapter_service as bridge
from plans.silver_city.src.services import device_travel, navigation_combat, public_navigation, public_walk
from plans.silver_city.src.services.combat import live, public_encounter
from plans.silver_city.src.services.combat.solo import SoloOptions


def _ready(monkeypatch):
    target = NS(operation=nullcontext, ensure_available=Mock(), binding=NS(pid=90, hwnd=63))
    base = NS(_lock=nullcontext(), target=target, ensure_ready=Mock(), drive_character=Mock(),
              _movement_enabled=True, _camera_enabled=True)
    host = NS(pid=801, game_pid=90, epoch=7, request=Mock(), info=dict(
        write_methods=["input.edge", "control.start", "control.update", "control.stop"],
        continuous_move=dict(version=1, supported=True, mode="continuous_move", owns_sprint=False,
                             unchanged="renew_only", min_lease_ms=20, max_lease_ms=150)))
    guard = NS(host=host, check=Mock(), check_manual_keys=Mock())
    monkeypatch.setattr(bridge.background_movement, "stop_channel", lambda target: nullcontext("stop"))
    monkeypatch.setattr(bridge, "WindowDrive", Mock(side_effect=AssertionError("unexpected transport")))
    monkeypatch.setattr(public_walk, "public_drive", Mock(return_value=nullcontext(guard)))
    monkeypatch.setattr(device_travel, "DeviceTravel", Mock())
    return base, guard


def test_public_walk_uses_same_session_for_controls_and_scene(monkeypatch, tmp_path):
    base, guard = _ready(monkeypatch)
    bridge.SilverCitySession.navigate(base, "map", (1, 2, 3), public_host_pid=801,
                                     fast_travel=False, traffic_output_dir=tmp_path)
    public_walk.public_drive.assert_called_once_with(base, "stop", 801, 20)
    session, planner = device_travel.DeviceTravel.call_args.args
    assert planner == "map" and session.host is guard.host and session.public_host_pid == 801
    assert session.motion_sampler().reader.host is guard.host
    assert session.traffic_output_dir == tmp_path
    session.drive_character("policy", forward_axis=True)
    base.drive_character.assert_called_once_with("policy", forward_axis=True, public_host_pid=801)


@pytest.mark.parametrize("options", [
    {"fast_travel": True}, {"devices": ["SMHook"]}, {"via_devices": ["a"]},
    {"trial": {}}, {"guide_tips": True}, {"public_host_pid": True},
    {"auto_combat": 1}, {"auto_combat": True, "on_combat": Mock()},
    {"auto_combat": SoloOptions(), "on_combat": Mock()},
])
def test_never_falls_back_to_an_unbound_action(monkeypatch, options):
    base, _ = _ready(monkeypatch)
    values = dict(fast_travel=False, public_host_pid=801)
    values.update(options)
    with pytest.raises(ValueError):
        bridge.SilverCitySession.navigate(base, "map", (1, 2, 3), **values)
    public_walk.public_drive.assert_not_called()
    base.drive_character.assert_not_called()


@pytest.mark.parametrize("options", [True, SoloOptions(auto_skill=False, reach_cm=154)])
def test_public_auto_combat_is_opt_in_and_requires_tap_before_travel(monkeypatch, options):
    base, guard = _ready(monkeypatch)
    args = dict(public_host_pid=801, fast_travel=False, auto_combat=options)
    with pytest.raises(TargetRuntimeError) as err:
        bridge.SilverCitySession.navigate(base, "map", (1, 2, 3), **args)
    assert err.value.code == "public_attack_unsupported"
    device_travel.DeviceTravel.assert_not_called()
    base.drive_character.assert_not_called()
    guard.host.request.assert_not_called()

    guard.host.info["write_methods"].append("input.tap")
    guard.host.info["input_tap"] = dict(version=1, supported=True, action_ids=[1, 2, 3, 4, 5, 6])
    bridge.SilverCitySession.navigate(base, "map", (1, 2, 3), **args)
    trip = device_travel.DeviceTravel
    assert trip.call_args.args[0].host is guard.host
    assert trip.call_args.kwargs["auto_combat"] is options
    assert trip.call_args.kwargs["on_combat"] is None
    trip.return_value.run.assert_called_once_with((1, 2, 3), trial=None, via_devices=None)


def test_callback_can_still_own_combat_on_host_without_tap(monkeypatch):
    base, guard = _ready(monkeypatch)
    callback = Mock()
    bridge.SilverCitySession.navigate(base, "map", (1, 2, 3), public_host_pid=801,
                                     fast_travel=False, on_combat=callback)
    options = device_travel.DeviceTravel.call_args.kwargs
    assert options["on_combat"] is callback and options["auto_combat"] is False
    guard.host.request.assert_not_called()


def _state(clock, *, combat=False):
    return dict(quality="ready", stationary=True, pose=dict(feet_xyz_cm=[clock, 2, 3]),
                sample=dict(source="live", generation=7, game_time_s=clock, center_source="player", read_ms=8),
                world=dict(map_id="SP_OW_Main", instance_id=12, visit_id=3, in_combat=combat),
                support=dict(grounded=True, falling=False), interaction=dict(evidence=dict(normal=True, busy=False)),
                control=dict(context="world", can_move=True, can_look=True, local_pawn=True,
                             player_controlled=True, paused=False, cursor_visible=False))


@pytest.fixture
def public_trip(monkeypatch):
    base, guard = _ready(monkeypatch)
    guard.host.info["write_methods"].append("input.tap")
    guard.host.info["input_tap"] = dict(version=1, supported=True, action_ids=[1, 2, 3, 4, 5, 6])
    session = public_navigation.PublicGroundSession(base, guard)
    session.motion_sampler = Mock(return_value=NS(sample=Mock(return_value=_state(2, combat=True))))
    monkeypatch.setattr(public_encounter, "PublicHost", Mock(side_effect=AssertionError("second session")))
    monkeypatch.setattr(live, "run_solo", Mock(side_effect=AssertionError("legacy combat")))
    return NS(session=session, auto_combat=SoloOptions(auto_ultimate=False), on_combat=None,
              check=guard.check, check_keys=guard.check_manual_keys, emit=Mock(), record=False,
              encounters=[], stand=Mock(return_value=_state(3)))


def _handoff(trip):
    interrupted = TargetRuntimeError("navigation_combat", "released", dict(input_released=True))
    route = dict(route_revision=5, target=dict(feet_cm=[100, 120, 0]))
    return navigation_combat.handle_combat(trip, interrupted, route, _state(1))


def test_public_combat_reuses_bound_host_epoch_and_guards(monkeypatch, public_trip):
    trip = public_trip
    report = dict(reason="outside_fight", released=True, frames=22, sent={"attack": 2})

    def encounter(host, *, guard, expected_epoch, timeout_s, options, log_path, **kwargs):
        assert host is trip.session.host and expected_epoch == host.epoch == 7
        assert options is trip.auto_combat and timeout_s == 300 and log_path is None
        counts = (trip.check.call_count, trip.check_keys.call_count)
        guard()
        assert (trip.check.call_count, trip.check_keys.call_count) == (counts[0]+1, counts[1]+1)
        return report

    run = Mock(side_effect=encounter)
    monkeypatch.setattr(public_encounter, "run_encounter", run)
    state = _handoff(trip)
    run.assert_called_once()
    trip.stand.assert_called_once_with(settle_push=True, wait_exit=True)
    assert state is trip.stand.return_value and trip.encounters[0]["report"] == report
    assert [c.args[0] for c in trip.emit.call_args_list] == ["combat_start", "combat_end", "combat_recovered"]


@pytest.mark.parametrize("report", [
    dict(reason="outside_fight"), dict(reason="outside_fight", released=False),
    dict(reason="outside_fight", released=1), dict(reason="transition", released=True),
    dict(reason="no_control", released=True), dict(reason="menu", released=True),
])
def test_public_combat_uncertain_exit_cannot_resume(monkeypatch, public_trip, report):
    run = Mock(return_value=report)
    monkeypatch.setattr(public_encounter, "run_encounter", run)
    with pytest.raises(TargetRuntimeError) as err:
        _handoff(public_trip)
    assert err.value.code == "navigation_combat_stopped"
    run.assert_called_once()
    assert not public_trip.encounters
    public_trip.stand.assert_not_called()
    assert [c.args[0] for c in public_trip.emit.call_args_list] == ["combat_start", "combat_stopped"]


def test_public_combat_unknown_tap_is_not_replayed(monkeypatch, public_trip):
    unknown = TargetRuntimeError("input_result_unknown", "lost tap", {"operation": "input.tap"})
    run = Mock(side_effect=unknown)
    monkeypatch.setattr(public_encounter, "run_encounter", run)
    with pytest.raises(TargetRuntimeError) as err:
        _handoff(public_trip)
    assert err.value is unknown and not public_trip.encounters
    run.assert_called_once()
    public_trip.stand.assert_not_called()


def test_public_combat_success_cannot_resume_in_other_scene(monkeypatch, public_trip):
    run = Mock(return_value=dict(reason="outside_fight", released=True))
    monkeypatch.setattr(public_encounter, "run_encounter", run)
    public_trip.stand.return_value["sample"]["generation"] += 1
    with pytest.raises(TargetRuntimeError) as err:
        _handoff(public_trip)
    assert err.value.code == "navigation_state_lost" and not public_trip.encounters
    run.assert_called_once()
    public_trip.stand.assert_called_once_with(settle_push=True, wait_exit=True)


@pytest.mark.parametrize("field,code", [
    ("game_pid", "motion_target_changed"), ("pid", "motion_target_changed"), ("epoch", "navigation_combat_stopped"),
])
def test_public_combat_changed_binding_never_dispatches(monkeypatch, public_trip, field, code):
    host = public_trip.session.host
    setattr(host, field, getattr(host, field) + 1)
    run = Mock(side_effect=AssertionError("battle started after change"))
    monkeypatch.setattr(public_encounter, "_run", run)
    with pytest.raises(TargetRuntimeError) as err:
        _handoff(public_trip)
    assert err.value.code == code
    if field == "epoch":
        assert err.value.detail["reason"] == "combat_scene_changed"
    run.assert_not_called()
    host.request.assert_not_called()
    public_trip.stand.assert_not_called()


@pytest.mark.parametrize("failure,receipt,status,expected", [
    ("public_host_rejected", True, {}, "drive_expired"),
    ("public_host_rejected", False, {}, "public_host_rejected"),
    ("public_host_rejected", True, {"control_owned": True}, "public_host_rejected"),
    ("public_host_rejected", True, {"control_active": True}, "public_host_rejected"),
    ("public_host_rejected", True, {"held_actions": ["W"]}, "public_host_rejected"),
    ("public_host_rejected", True, {"control_faulted": None}, "public_host_rejected"),
    ("input_result_unknown", True, {}, "input_result_unknown"),
])
def test_expired_update_requires_release_and_independent_idle(monkeypatch, failure, receipt, status, expected):
    base, guard = _ready(monkeypatch)
    guard.host.request.return_value = dict(
        {"control_active": False, "control_owned": False, "control_faulted": False, "held_actions": []}, **status)
    base.drive_character.side_effect = TargetRuntimeError(
        failure, "expired", dict(operation="control.update", reason="CONTROL_EXPIRED", input_released=receipt))
    with pytest.raises(TargetRuntimeError) as err:
        public_navigation.PublicGroundSession(base, guard).drive_character("policy", forward_axis=True)
    assert err.value.code == expected
    assert base.drive_character.call_count == 1
