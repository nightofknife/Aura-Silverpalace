"""Device range and passive handoff tests. No game process or input."""
from copy import deepcopy
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_movement as mm
from plans.silver_city.src.services.arrival import Arrival
from plans.silver_city.src.services.ground_path import GroundPath
import test_silver_device_travel as fixtures
from test_silver_material_device_arrival import approach, hide_prompt_until_turn
from test_silver_material_movement import setup_trip, GOAL, LINK, STOP


def motion(pos):
    state = fixtures.world(pos, stationary=False)
    state["world"]["in_combat"] = False
    del state["interaction"]
    return state


def test_only_terminal_walk_inherits_material_condition_and_override_wins():
    t = approach()
    arrival = Arrival.condition(lambda state: True)
    t.move.final_arrival = arrival
    t.move.on_final_stop = Mock()
    t.move.ground(None, (123, 12, 1), timeout_ms=3000, on_event=None)
    assert t.game.navigate.call_args.kwargs["arrival"] is arrival
    t.move.ground(None, (123, 12, 1), timeout_ms=3000, final=False, on_event=None)
    assert "arrival" not in t.game.navigate.call_args.kwargs
    override = Arrival.exact()
    t.move.ground(None, (123, 12, 1), timeout_ms=3000, on_event=None, arrival=override)
    assert t.game.navigate.call_args.kwargs["arrival"] is override
    assert t.walk()
    assert t.game.navigate.call_args.kwargs["arrival"].mode == "radius"


def test_ordered_trip_checks_final_condition_on_both_sides_of_ground_session(monkeypatch):
    session, move, navigator = setup_trip()
    move.final_arrival = Arrival.condition(lambda state: True)
    planner = SimpleNamespace(info=navigator.nav.info, route_style="fastest", bind_actor=Mock())
    monkeypatch.setattr(mm, "FastestPlanner", Mock(return_value=nullcontext(planner)))
    def run(trip, goal, *, via_devices):
        assert goal == GOAL and via_devices == (LINK,)
        assert trip.arrival is move.final_arrival
        assert trip.walk(SimpleNamespace(points_cm=[GOAL])) is None
        return dict(STOP)
    monkeypatch.setattr(mm._MaterialTransfers, "run", run)
    navigator._walk(GOAL, (LINK,))
    assert session.navigate.call_args.kwargs["arrival"] is move.final_arrival


def test_observed_10133_stop_matches_even_though_it_missed_the_old_waypoint():
    t = approach()
    origin = [80956.742802, 109328.589055, 32781.898115]
    action = dict(t.action, aim_xyz_cm=origin, trigger={"feet_cm":origin}, setup_id=10133)
    rule = mm._device_arrival(action,t.path,None)
    assert rule.matches(motion([80946.14, 109426.85, 32784.05]),
                        (80944.771494423,109488.140575817,32786.085081907))


@pytest.mark.parametrize("radius", [100., 150., 200.])
def test_radius_is_measured_from_lift_marker_and_floor_not_planned_stance(radius):
    t = approach()
    t.action["trigger_radius_cm"] = radius
    t.action["aim_xyz_cm"] = (400., 0., 330.)
    t.action["trigger"]["feet_cm"] = [301., 0., 0.]
    t.walk()
    rule = t.game.navigate.call_args.kwargs["arrival"]
    assert (rule.radius_cm, rule.tolerance_z_cm, rule.center_cm) == (radius,45,(400.,0.,0.))
    assert rule.fallback_to_point
    goal = t.path.points_cm[-1]
    assert rule.matches(motion([400+radius-.1, 0., 45.]), goal)
    assert not rule.matches(motion([400+radius, 0., 0.]), goal)
    assert not rule.matches(motion([400., 0., 45.1]), goal)
    assert not t.game.sent


def test_hook_10171_deviation_is_a_probe_not_a_guessed_interaction():
    # The 65.9 cm error in the 10171 recording lacks a prompt. It can request
    # a fresh observation, but a missing prompt must restore point arrival.
    t = approach(hook=True, offset=65.9)
    hide_prompt_until_turn(t, appear=False)
    assert t.walk() is None
    first, fallback = t.game.navigate.call_args_list
    rule = first.kwargs["arrival"]
    goal = t.path.points_cm[-1]
    assert rule.mode == "condition" and rule.fallback_to_point
    assert rule.matches(motion(t.stop["after"]["feet_xyz_cm"]), goal)
    assert not rule.matches(motion((goal[0]+t.path.corridor_cm+1, *goal[1:])), goal)
    assert not rule.matches(motion((*goal[:2], goal[2]+80)), goal)
    assert "arrival" not in fallback.kwargs
    assert not t.game.sent


def descent():
    case = fixtures.DescentTests()
    case.setUp()
    action = case.action
    target = action["trigger"]["feet_cm"]
    start = (target[0]-700, *target[1:])
    path = GroundPath([start, target], revision=8)
    guard = SimpleNamespace(pid=10, service={"generation":1}, check_manual_keys=Mock(), check=Mock())
    move = mm.MaterialMovement(case.game, guard, host_pid=12)
    trip = mm._MaterialTransfers(move, object(), case.nav, devices=[action["kind"]], record=False)
    case.route["segments"] = [dict(corridor=[action["from_surface"]]), action]
    assert not trip._arrived(fixtures.world(start), action, case.route, path)
    stop = dict(stationary=True, background=True, system_input=False, released=True,
                after=deepcopy(case.game.live["pose"]))
    correct = Mock()
    def ground(nav, goal, **opts):
        opts["on_event"](dict(stage="start", state={"sample":{"generation":12}}))
        opts["on_event"](dict(stage="walk_end", report=stop))
        correct()
        return dict(stop, ok=True)
    case.game.navigate = Mock(side_effect=ground)
    return SimpleNamespace(trip=trip, action=action, game=case.game, case=case, path=path,
                           walk=lambda:trip.walk(path,action), correct=correct, stop=stop)


def entry(action, along, side, height=0):
    center = action["trigger_center_cm"]
    fx, fy = action["forward_xy"]
    return (center[0]+along*fx-side*fy, center[1]+along*fy+side*fx,
            center[2]-action["trigger_extent_cm"][2]+height)


def test_descent_uses_oriented_half_box_and_rechecks_real_prompt_then_exit():
    t = descent()
    selected = t.walk()
    assert selected and not t.game.sent
    rule = t.game.navigate.call_args.kwargs["arrival"]
    assert rule.mode == "condition"
    goal = t.path.points_cm[-1]
    assert rule.matches(motion(entry(t.action, -100., 150.)),goal)
    for along,side,height in [(5.,0.,0.), (-151.,0.,0.), (-5.,201.,0.),(-60.,5.,80.)]:
        assert not rule.matches(motion(entry(t.action,along,side,height)),goal)
    t.correct.assert_not_called()
    t.trip.transfer(t.case.route,t.action,handoff=selected)
    assert t.game.sent == [("f",1)]
    assert t.trip.transfers[0]["check"]["position_ok"]


def test_descent_takeover_between_stop_and_prompt_is_observed_not_pressed():
    t = descent()
    busy = fixtures.world(t.case.start,busy=True,grounded=False)
    busy["interaction"]["evidence"] = {"busy":True, "setup":t.action["setup_id"]}
    t.game.live = busy
    handoff = t.walk()
    assert handoff and not t.game.sent and not t.game.turns
    t.game.stream = lambda **kwargs: (t.game.frame(s) for s in t.game.flight)
    t.trip.transfer(t.case.route, t.action, handoff=handoff)
    assert t.trip.transfers[0]["activation"]=="automatic"
    assert t.trip.transfers[0]["check"]["position_ok"] and not t.game.sent
    t.correct.assert_not_called()


@pytest.mark.parametrize("why", ["blocked", "wrong_device", "off_edge", "wrong_exit"])
def test_descent_cannot_advance_blindly_or_press_f_on_mismatch(why):
    t = descent()
    if why=="blocked":
        t.game.live["interaction"]["evidence"]["blocked"] = True
    elif why=="wrong_device":
        t.game.live["interaction"]["setup_id"] += 1
    elif why=="off_edge":
        t.stop["after"]["feet_xyz_cm"] = entry(t.action, 60., 0.)
    elif why=="wrong_exit":
        t.case.nav.locate.side_effect = lambda p, **kw: dict(t.case.locate(p),surface=-1)
    with pytest.raises(TargetRuntimeError) as failure:
        t.walk()
    assert failure.value.code=="device_unconfirmed"
    t.correct.assert_not_called()
    assert not t.game.sent and not t.game.turns
    assert t.game.navigate.call_count==1


def test_start_match_without_drive_still_rechecks_the_real_device():
    t = descent()
    t.game.navigate.side_effect = None
    t.game.navigate.return_value = dict(t.stop,walks=[],ok=True)
    assert t.walk()
    assert not t.game.sent and not t.game.turns


def test_descent_without_prompt_can_look_but_cannot_take_an_extra_step():
    t = descent()
    t.game.live["interaction"] = dict(selection="none", usable=False, evidence=dict(busy=False, normal=True))
    t.game.live["pose"]["camera_xyz_cm"] = [140470., 18900., 34400.]
    with pytest.raises(TargetRuntimeError) as error:
        t.walk()
    assert error.value.code == "device_unconfirmed"
    assert t.game.turns and not t.game.sent
    assert all(not any(turn.axes) for turn in t.game.turns)
    assert t.game.navigate.call_count == 1
    t.correct.assert_not_called()


def test_unrelated_or_stale_takeover_does_not_authorize_a_key():
    t = descent()
    t.game.live["interaction"]["evidence"] = {"busy":True,"setup":30139}
    with pytest.raises(TargetRuntimeError) as error:
        t.trip.transfer(t.case.route,t.action,handoff=t.walk())
    assert error.value.code=="device_unexpected_handoff"
    t.game.live["sample"]["read_ms"] = 200
    with pytest.raises(TargetRuntimeError) as error:
        t.walk()
    assert error.value.code=="device_unexpected_handoff"
    assert not t.game.sent and not t.trip.submitted
