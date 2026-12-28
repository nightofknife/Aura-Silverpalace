"""Offline PC teleport selection, state transitions and receipt checks."""
from dataclasses import replace
from math import dist
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import fast_travel_input as live, fast_travel_query as query
from plans.silver_city.src.services import device_travel as trips
from plans.silver_city.src.services.fast_travel import FastTravelOptions, Pin, atlas, choose, project, unpack

END = [50000, 0, 1000]
ORIGIN = [0, 0, 1000]
OPTIONS = dict(capabilities=[], max_transfers=0, route_style="fastest")
PIN = Pin(11112401, 100001001001, "莫戈街", "临河区", (49100, 0, 1000),
          True, (49000, 0, 1094), -80)


def test_ordinary_pins_come_from_main_world_only():
    pins = atlas()
    assert len(pins) == 20 and len({p.id for p in pins}) == 20
    assert all(p.unlocked is None and p.spawn_cm is None for p in pins)
    assert {p.id for p in pins}.isdisjoint({11212403, 61132401, 11412410, 11422410})
    assert (pins[0].id, pins[0].block_id) == (PIN.id, PIN.block_id)
    cmd = query.catalog([(p.id, p.block_id) for p in pins])
    assert len(cmd) < 32768 and cmd.count(b"\n") == 1
    assert all(s not in cmd for s in (b"Broadcast", b"Req_", b"OnClickTag", b"TryJumpToTag"))
    with pytest.raises(ValueError):
        query.catalog([("id", PIN.block_id)])
    with pytest.raises(ValueError):
        query.catalog([(PIN.id, 105001001001)])


def test_three_distinct_unlock_states_and_busy_world():
    text = "busy|11112401,1,135269.084,33873.070,32223.88,-155.638|11112402,0|11122401,?"
    ready, pins = unpack(text, atlas()[:3])
    assert not ready
    assert [p.unlocked for p in pins] == [True, False, None]
    assert pins[0].yaw == -155.638
    assert pins[0].spawn_cm != pins[0].marker_cm
    assert not pins[1].spawn_cm and not pins[2].spawn_cm


@pytest.mark.parametrize("text", [
    "", "X/catalog", "ready|11112402,0", "ready|11112401,2", "ready|11112401,1",
    "ready|11112401,1,nan,2,3,4", "ready|11112401,1,2,3,4,181", "ready|11112401,0|11112401,1",
])
def test_incomplete_displaced_and_nonfinite_rows_fail_closed(text):
    with pytest.raises(ValueError):
        unpack(text, atlas()[:1])


@pytest.mark.parametrize("options", [
    {"seconds": 0}, {"seconds": True}, {"seconds": float("inf")}, {"min_saving": -1},
    {"point_ids": (1, 1)}, {"point_ids": (True,)}, {"point_ids": (0,)},
])
def test_invalid_travel_cost_or_pin_filter(options):
    with pytest.raises(ValueError):
        FastTravelOptions(**options)


class Planner:
    info = dict(map_id="SP_OW_Main")
    route_style = "fastest"

    def __init__(self, seconds=90):
        self.seconds = seconds
        self.predictions = {}
        self.checked = []
        self.direct = []

    def bind_actor(self, actor):
        return actor

    def locate(self, xyz, **kwargs):
        return dict(status="ok", surface=kwargs.get("surface", int(xyz[0])), feet_cm=xyz)

    def surfaces(self, xyz, **kw):
        return dict(status="ok", candidates=[dict(surface=int(xyz[0]), offset_cm=[0, 0, -94],
                                                  feet_cm=[*xyz[:2], xyz[2]-94])])

    def plan(self, origin, goal, **kwargs):
        self.direct.append(list(origin))
        return dict(status="ok", estimated_seconds=self.seconds, cost_model="pc_actor", segments=[])

    def arrival_bounds(self, origins, goal, **kwargs):
        return dict(status="ok", seconds=[dist(start[:2], goal[:2])/701 for start in origins])

    def preview(self, origin, goal, **kwargs):
        self.checked.append((origin, kwargs))
        answer = dict(status="ok", preview=True, cost_model="pc_actor", links=[], estimated_seconds=4)
        answer.update(self.predictions.get(origin[0], {}))
        return answer


def pick(nav, pins, origin=ORIGIN, *, settings=FastTravelOptions(), **kwargs):
    return choose(nav, origin, END, pins, options=OPTIONS, heading=dict(camera_pitch=18),
                  travel=settings, check=lambda: None, **kwargs)


def test_unlocked_pin_with_real_shorter_route_beats_nearest_on_another_floor():
    nav = Planner()
    upstairs = replace(PIN, id=11112402, spawn_cm=(50000, 0, 2500))
    detour = replace(PIN, id=11122401, spawn_cm=(49800, 0, 1094))
    nav.predictions[50000] = dict(status="unreachable")
    nav.predictions[49800] = dict(estimated_seconds=30)
    p, direct, report = pick(nav, [upstairs, PIN, detour, replace(PIN, id=44, unlocked=False)])
    assert p.id == PIN.id and p.feet_cm == (49000, 0, 1000)
    assert report["point_id"] == PIN.id and direct is None
    assert len(nav.checked) == 3 and not nav.direct
    assert nav.checked[-1][1]["camera_yaw"] == PIN.yaw
    assert nav.checked[-1][1]["camera_pitch"] == 0
    assert any(r["point_id"] is None and r["status"] == "slower_bound" for r in report["candidates"])


def test_margin_and_equal_total_prefer_direct_without_replanning():
    for duration, expected in ((16.4, False), (18, False), (18.1, True)):
        nav = Planner(duration)
        p, direct, _ = pick(nav, [PIN], [42000, 0, 1000])
        assert bool(p) == expected
        assert direct["estimated_seconds"] == duration and len(nav.direct) == 1


def test_unavailable_out_of_scope_and_unproven_candidates_do_not_win():
    for changes in (dict(status="coverage_unknown"), dict(cost_model="estimated"),
                    dict(links=["disabled"]), dict(preview=False), dict(estimated_seconds=-1)):
        nav = Planner()
        nav.predictions[49000] = changes
        assert pick(nav, [PIN], allowed=set())[0] is None
    assert pick(Planner(), [PIN], settings=FastTravelOptions(point_ids=()))[0] is None
    assert pick(Planner(), [PIN], [49000, 0, 1000])[0] is None


def test_no_guessing_a_layer_or_using_marker_as_spawn():
    nav = Planner()
    assert not project(nav, replace(PIN, unlocked=None))
    nav.surfaces = Mock(return_value=dict(status="outside_coverage"))
    assert not project(nav, PIN)
    nav.surfaces.assert_called_once_with(PIN.spawn_cm, snap_z_cm=140)
    nav.surfaces.return_value = dict(status="ok", candidates=[
        dict(surface=1, feet_cm=[49000, 0, 1000], offset_cm=[0, 0, -94]),
        dict(surface=2, feet_cm=[49000, 0, 1080], offset_cm=[0, 0, -14])])
    assert not project(nav, PIN)
    nav.surfaces.return_value["candidates"] = [dict(surface=5, feet_cm=[49000, 0, 1200], offset_cm=[0, 0, 106])]
    assert not project(nav, PIN)


def state(p, seq=1, generation=1):
    return dict(quality="ready", stationary=True, world=dict(map_id="SP_OW_Main"),
                sample=dict(source="live", center_source="player", generation=generation, seq=seq,
                            game_time_s=seq*.05, read_ms=5),
                pose=dict(feet_xyz_cm=list(p), yaw=80, pitch=0),
                control=dict(context="world", can_move=True, can_look=True, player_controlled=True,
                             local_pawn=True, cursor_visible=False, paused=False),
                support=dict(grounded=True, falling=False), interaction=dict(evidence=dict(normal=True, busy=False)))


@pytest.fixture
def trip(monkeypatch):
    session = Mock()
    session.target.binding = SimpleNamespace(pid=72)
    session.motion_sampler.return_value.stream.side_effect = lambda **_: (state(ORIGIN, i) for i in range(1, 6))
    obj = trips.DeviceTravel(session, Planner(), check=lambda: None, fast_travel=True, max_transfers=0)
    obj.generation = 1
    monkeypatch.setattr(live.background_camera, "_status", lambda pid: {"generation": 1})
    monkeypatch.setattr(live, "sleep", lambda _: None)
    return obj


def test_short_trip_does_not_even_open_the_catalog(trip):
    trip.nav.seconds = 3
    with patch.object(live, "read_pins", side_effect=AssertionError("unnecessary read")):
        st, route = trip._departure(state(ORIGIN), [800, 0, 1000])
    assert st["pose"]["feet_xyz_cm"] == ORIGIN and route["estimated_seconds"] == 3
    assert trip.travel_decision["reason"] == "short_walk"
    trip.session.press_key.assert_not_called()


def test_failed_short_braking_prediction_cannot_trigger_a_city_detour(trip, monkeypatch):
    missed = dict(status="coverage_unknown", reason="no_feasible_prediction")
    trip.nav.plan = Mock(return_value=missed)
    trip.nav.preview = Mock(return_value=dict(status="ok", estimated_seconds=.15, cost_model="estimated"))
    monkeypatch.setattr(live, "read_pins", Mock(side_effect=AssertionError("wrong departure")))
    _, route = trip._departure(state(ORIGIN), [44, 0, 1000])
    assert route is missed and trip.travel_decision["reason"] == "short_walk"
    assert trip.nav.preview.call_args.kwargs["route_style"] == "short"
    trip.session.press_key.assert_not_called()


def test_passive_status_is_fresh_and_never_sends_ui_input(trip, monkeypatch):
    replies = iter([(True, (PIN,)), (True, (replace(PIN, unlocked=False, spawn_cm=None),))])
    monkeypatch.setattr(live, "read_pins", lambda _: next(replies))
    ready = Mock(return_value="world")
    monkeypatch.setattr(live, "_request", ready)
    info = live.status(trip.session, trip.nav)
    assert info["ready"] and info["points"][0]["feet_cm"] == (49000, 0, 1000)
    ready.return_value = "wait"
    info = live.status(trip.session, trip.nav)
    assert not info["ready"] and info["points"][0]["unlocked"] is False
    assert info["points"][0]["feet_cm"] is None
    assert all(r.args[2] == "world" and not r.kwargs.get("write") for r in ready.call_args_list)
    trip.session.press_key.assert_not_called()


def test_explicit_pin_uses_live_record_and_is_not_a_route(trip, monkeypatch):
    monkeypatch.setattr(live, "read_pins", lambda _: (True, [PIN]))
    trip.stand = Mock(return_value=state(ORIGIN))
    ui = Mock(side_effect=["world", "map", "selected", "ready", "submitted", "world"])
    monkeypatch.setattr(live, "_request", ui)
    trip.session.motion_sampler.return_value.stream.side_effect = [
        iter(state([49000, 0, 990], i) for i in range(1, 4))]
    with pytest.raises(TargetRuntimeError, match="available"):
        trip.to_pin(11212403)
    assert trip.to_pin(PIN.id)["teleport"]["status"] == "landed"
    with pytest.raises(TargetRuntimeError, match="already attempted"):
        trip.to_pin(PIN.id)
    trip.session.press_key.assert_called_once_with("m")
    assert not trip.nav.direct


def test_conditional_fallback_is_only_before_starting_a_map_operation(trip):
    with patch.object(live, "read_pins", side_effect=TargetRuntimeError("fast_travel_catalog", "missing")):
        assert trip._departure(state(ORIGIN), END)[1] is None
    assert trip.travel_decision["reason"] == "fast_travel_catalog"
    with patch.object(live, "read_pins", side_effect=TargetRuntimeError("movement_interrupted", "stop")):
        with pytest.raises(TargetRuntimeError, match="stop"):
            trip._departure(state(ORIGIN), END)
    trip.session.press_key.assert_not_called()


def test_required_visits_and_device_trials_never_teleport(trip):
    trip._departure = Mock(side_effect=AssertionError("teleport not allowed"))
    trip.limit = 1
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END, via_devices=["required"])
    assert err.value.code == "navigation_scope"
    with pytest.raises(ValueError):
        trip.run(END, trial={"setup_id": 10})
    trip._departure.assert_not_called()


def test_fight_on_landing_preempts_replanning_and_keeps_submission_receipt(trip, monkeypatch):
    combat = state([49000, 0, 990])
    combat["world"]["in_combat"] = True
    trip.stand = Mock(return_value=state(ORIGIN))
    trip.session.motion_sampler.return_value.stream.side_effect = [iter([combat])]
    monkeypatch.setattr(live, "read_pins", lambda pid: (True, [PIN]))
    ui = Mock(side_effect=["world", "map", "selected", "ready", "submitted"])
    monkeypatch.setattr(live, "_request", ui)
    trip.walk = Mock()
    with pytest.raises(TargetRuntimeError) as error:
        trip.run(END)
    assert error.value.code == "navigation_combat"
    assert error.value.detail["phase"] == "fast_travel_landing"
    assert error.value.detail["teleport"]["status"] == "submitted"
    trip.session.press_key.assert_called_once_with("m")
    trip.walk.assert_not_called()


def test_full_trip_only_walks_from_real_feet_after_loading(trip, monkeypatch):
    actual = [49000.5, -0.5, 990]
    # A bridge generation change is not required. Duplicates, the old
    # position and a clock reset must not count as a stable landing.
    samples = [state(ORIGIN), state(actual, 2), state(actual, 3)]
    samples[1]["sample"]["reset"] = "position_jump"
    samples[2]["sample"]["duplicate"] = True
    samples.extend(state(actual, i) for i in range(4, 7))
    arrival = [state(actual, i) for i in range(10, 13)]
    trip.stand = Mock(side_effect=[state(ORIGIN), state(ORIGIN), arrival[-1], state(END)])
    trip.session.motion_sampler.return_value.stream.side_effect = [iter(samples)]
    monkeypatch.setattr(live, "read_pins", lambda pid: (True, [PIN]))
    ui = Mock(side_effect=["world", "X/blocked", "wait", "map", "selected", "wait", "ready", "submitted", "world"])
    monkeypatch.setattr(live, "_request", ui)
    trip.nav.plan = Mock(return_value=dict(status="ok", start={"requested_cm": actual},
                                           target=dict(feet_cm=END, radius_xy_cm=35, tolerance_z_cm=20),
                                           segments=[dict(kind="walk", corridor=[int(END[0])])]))
    monkeypatch.setattr(trips, "first_leg", lambda *a, **kw: ("walk", None))
    trip.walk = Mock(return_value=None)
    result = trip.run(END)
    trip.nav.plan.assert_called_once()
    assert trip.nav.plan.call_args.args == (actual, END)
    assert trip.nav.plan.call_args.kwargs["camera_yaw"] == 80
    trip.walk.assert_called_once_with("walk", None)
    trip.session.press_key.assert_called_once_with("m")
    assert result["ok"] and result["teleport"]["status"] == "landed"
    assert result["teleport"]["actual_cm"] == actual
    assert not result["transfers"] and result["presses"] == 0
    assert [r.args[2] for r in ui.call_args_list if r.kwargs["write"]] == ["select", "submit"]


@pytest.mark.parametrize("case", ["unknown", "wrong_floor", "new_session", "still_at_origin", "across_wall"])
def test_no_second_click_or_walk_after_ambiguous_transfer(case, trip, monkeypatch):
    target = [49000, 0, 1000]
    if case == "wrong_floor":
        target[2] += 700
    if case == "still_at_origin":
        target = ORIGIN
    if case == "across_wall":
        target[0] += 80
        locate = trip.nav.locate
        trip.nav.locate = lambda p, **kw: dict(status="outside_coverage") if "surface" in kw else locate(p)
    monkeypatch.setattr(live, "read_pins", lambda pid: (True, [PIN]))
    trip.stand = Mock(return_value=state(ORIGIN))
    trip.session.motion_sampler.return_value.stream.side_effect = [
        iter(state(target, i, 2 if case == "new_session" else 1) for i in range(1, 6))]
    sent = TargetRuntimeError("input_result_unknown", "no reply") if case == "unknown" else "submitted"
    ui = Mock(side_effect=["world", "map", "selected", "ready", sent, "world"])
    monkeypatch.setattr(live, "_request", ui)
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.detail["teleport"]["point_id"] == PIN.id
    assert err.value.detail["teleport"]["status"] == ("unknown" if case == "unknown" else "submitted")
    assert [c.args[2] for c in ui.call_args_list].count("submit") == 1
    assert not trip.nav.direct
    assert trip.session.press_key.call_args_list == [call("m")]


def test_lock_change_cannot_fall_back_to_click_or_walk(trip, monkeypatch):
    monkeypatch.setattr(live, "read_pins", lambda pid: (True, [PIN]))
    ui = Mock(side_effect=["world", "map", "X/locked", "map", "map", "world"])
    monkeypatch.setattr(live, "_request", ui)
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == "fast_travel_rejected"
    assert trip.session.press_key.call_args_list == [call("m"), call("esc")]
    assert "submit" not in [c.args[2] for c in ui.call_args_list]
    assert not trip.nav.direct


def test_manual_stop_after_click_preserves_pending_receipt_without_more_input(trip, monkeypatch):
    monkeypatch.setattr(live, "read_pins", lambda _: (True, [PIN]))
    ui = Mock(side_effect=["world", "map", "selected", "ready", "submitted"])
    monkeypatch.setattr(live, "_request", ui)
    def stop_after_submit():
        if trip.teleport and trip.teleport["status"] == "submitted":
            raise TargetRuntimeError("movement_interrupted", "Esc")
    trip.guard = stop_after_submit
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == "movement_interrupted"
    assert err.value.detail["teleport"]["status"] == "submitted"
    trip.session.press_key.assert_called_once_with("m")
    assert not trip.nav.direct
    assert ui.call_count == 5
