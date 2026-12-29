"""Exercise the real interaction/release guards with offline PC receipts."""
from copy import deepcopy
from math import dist
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_movement as mm
from plans.silver_city.src.services import material_timing
from plans.silver_city.src.services.ground_path import GroundPath
import test_silver_device_travel as fixtures
from test_silver_type2_hook import replay


def approach(*, hook=False, offset=65.9):
    case = fixtures.HookHandoffTests() if hook else fixtures.DeviceTravelTests()
    case.setUp()
    game, action = case.game, case.action
    x, y, z = action["trigger"]["feet_cm"]
    if hook:
        game.live["pose"]["feet_xyz_cm"] = [x-offset, y, z]
        goal = (x, y, z)
    else:
        goal = (x-160, y, z)
    start = (x-600, y, z)
    path = GroundPath((start, goal), revision=8)
    guard = SimpleNamespace(pid=10, service={"generation":1}, check_manual_keys=Mock(), check=Mock())
    move = mm.MaterialMovement(game, guard, host_pid=12)
    trip = mm._MaterialTransfers(move, object(), case.nav, devices=[action["kind"]],
                                 hook_map=getattr(case, "index", None), record=False)
    case.route["segments"] = [case.route.get("segments", [dict(corridor=[123])])[0], action]
    initial = fixtures.world(start)
    initial["interaction"]["usable"] = False
    assert not trip._arrived(initial, action, case.route, path)
    stop = dict(stationary=True, background=True, system_input=False, released=True,
                after=deepcopy(game.live["pose"]))
    correct = Mock()
    move.on_stop = Mock()
    move.on_ground_arrival = Mock()
    def ground(nav, goal, **options):
        assert options["devices"] == () and options["public_host_pid"] == 12
        game.in_ground = True
        try:
            options["on_event"](dict(stage="start", state={"sample":{"generation":12}}))
            options["on_event"](dict(stage="walk_end", report=stop))
            correct()
            return dict(stop, ok=True)
        finally:
            game.in_ground = False
    game.navigate = Mock(side_effect=ground)
    return SimpleNamespace(game=game, trip=trip, action=action, path=path, move=move, correct=correct,
                           stop=stop, case=case, walk=lambda: trip.walk(path, action))


def hide_prompt_until_turn(test, appear=True):
    game = test.game
    visible = game.live["interaction"]
    game.live["interaction"] = dict(selection="none", usable=False,
                                    evidence=dict(busy=False, normal=True))
    frame = game.frame
    def look(state):
        if game.turns:
            assert not game.in_ground
            if appear:
                game.live["interaction"] = visible
        return frame(state)
    game.frame = look


def test_lift_uses_real_trigger_and_two_read_interaction(tmp_path):
    t = approach()
    assert dist(t.stop["after"]["feet_xyz_cm"], t.path.points_cm[-1]) > t.path.radius_cm
    with material_timing.recording(tmp_path) as rec:
        handoff = t.walk()
        events = [r["event"] for r in rec.rows]
    assert "device_range_ready" in events and "device_range_aim" not in events
    assert handoff and not t.game.sent and not t.game.turns
    t.move.on_stop.assert_called_once()
    t.move.on_ground_arrival.assert_not_called()
    t.correct.assert_not_called()
    t.trip.transfer(t.case.route, t.action, handoff=handoff)
    assert t.game.sent == [("f", 1)] and t.trip.transfers[0]["check"]["position_ok"]


@pytest.mark.parametrize("hook", [False, True])
def test_short_coast_with_no_prompt_may_only_turn_then_handoff(hook):
    t = approach(hook=hook)
    hide_prompt_until_turn(t)
    result = t.walk()
    assert result and t.game.turns and not t.game.sent
    assert all(not any(turn.axes) for turn in t.game.turns)
    t.correct.assert_not_called()
    t.game.final_change = lambda frame: frame["interaction"].update(usable=False)
    with pytest.raises(TargetRuntimeError) as failure:
        t.trip.transfer(t.case.route, t.action, handoff=result)
    assert failure.value.code == "device_selection_changed"
    assert not t.game.sent


@pytest.mark.parametrize("hook", [False, True])
def test_no_match_falls_back_once_to_the_original_stance(hook):
    t = approach(hook=hook)
    hide_prompt_until_turn(t, appear=False)
    assert t.walk() is None
    assert 0 < len(t.game.turns) <= 24 and not t.game.sent
    assert t.game.navigate.call_count == 2
    assert t.game.navigate.call_args_list[0].args == t.game.navigate.call_args_list[1].args
    t.correct.assert_called_once()


@pytest.mark.parametrize("field,value", [
    ("released", False), ("background", False), ("stationary", False), ("system_input", True),
    ("handoff", True), ("after", {}), ("after", {"feet_xyz_cm":[float("nan"), 1, 2]}),
])
def test_no_device_check_with_invalid_stop(field, value):
    t = approach()
    t.stop[field] = value
    t.trip.stand = Mock(side_effect=AssertionError("unconfirmed release"))
    if field in ("background", "stationary", "system_input"):
        with pytest.raises(TargetRuntimeError):
            t.walk()
    else:
        assert t.walk() is None
    assert not t.game.turns and not t.game.sent


@pytest.mark.parametrize("why", ["outside", "floor", "wrong", "ambiguous", "already_submitted"])
def test_lift_never_assumes_a_two_metre_range_or_identity(why):
    t = approach()
    if why == "outside":
        t.action["trigger_radius_cm"] = 70.
    if why == "floor":
        t.stop["after"]["feet_xyz_cm"][2] += 120
    if why == "wrong":
        t.game.live["interaction"]["setup_id"] += 1
    if why == "ambiguous":
        t.game.live["interaction"]["selection"] = "ambiguous"
    if why == "already_submitted":
        t.trip.submitted.add(t.action["link_id"])
    assert t.walk() is None
    t.correct.assert_called_once()
    assert not t.game.sent and not t.game.turns


@pytest.mark.parametrize("why", ["off_corridor", "wrong_direction", "wrong_exit", "floor", "no_prompt_far"])
def test_hook_checks_current_corridor_direction_and_predicted_landing(why):
    t = approach(hook=True, offset=170. if why=="no_prompt_far" else 65.9)
    if why == "off_corridor":
        t.case.route["segments"][0]["corridor"] = [-1]
    if why == "wrong_direction":
        t.action["direction"] = "A_to_B"
    if why == "wrong_exit":
        t.case.index.meta = dict(t.case.index.meta, mesh_revision="obsolete")
    if why == "floor":
        t.stop["after"]["feet_xyz_cm"][2] += 90
    if why == "no_prompt_far":
        hide_prompt_until_turn(t)
    assert t.walk() is None and not t.game.sent and not t.game.turns
    t.correct.assert_called_once()


def test_selected_spline_outside_coordinate_tolerance_keeps_device_protocol():
    t = approach(hook=True)
    handoff = t.walk()
    assert handoff and not t.game.sent and not t.game.turns
    t.correct.assert_not_called()
    t.game.flight = [fixtures.world(busy=True, grounded=False),
                     *[fixtures.world(t.case.ba["settled"]["feet_cm"])] * 3]
    t.trip.transfer(t.case.route, t.action, handoff=handoff)
    assert t.game.sent == [("f", 1)] and t.trip.transfers[0]["check"]["position_ok"]


def test_previous_landing_near_hook_can_turn_before_walking():
    t = approach(hook=True)
    t.game.in_ground = False
    hide_prompt_until_turn(t)
    start = t.game.live["pose"]["feet_xyz_cm"]
    path = GroundPath((start, t.path.points_cm[-1]), revision=8)
    assert not t.trip._arrived(t.game.live, t.action, t.case.route, path)
    assert t.trip.walk(path, t.action)
    assert t.game.turns and not t.game.sent
    t.game.navigate.assert_not_called()


@pytest.mark.parametrize("wrong_surface", [False, True])
def test_selected_fixed_hook_at_the_observed_overshoot_distance(replay, wrong_surface):
    # Reuse the verified 20019 prompt. The 65.9 cm horizontal overshoot
    # comes from the 10171 movement log, which does not contain a prompt.
    source, route, action, frame = replay
    t = approach(hook=True)
    t.trip.index, t.trip.nav = source.index, source.nav
    t.trip._approach_route = route
    x, y, z = action["trigger"]["feet_cm"]
    path = GroundPath(((x-600, y, z), (x, y, z)), revision=1)
    pos = [x+65.9, y, z]
    t.game.live = dict(frame, stationary=True, pose={"feet_xyz_cm":pos})
    t.stop["after"] = t.game.live["pose"]
    source.nav.fixed_landing.return_value["origin_cm"] = pos
    if wrong_surface:
        source.nav.fixed_landing.return_value["expected_surface"] += 1
    handoff = t.trip.walk(path, action)
    assert bool(handoff) == (not wrong_surface)
    assert t.correct.called == wrong_surface
    assert source.nav.fixed_landing.called
    assert not t.game.sent


def test_10133_sand_approach_is_inside_lift_after_61_cm_overshoot():
    # Real 2026-12-30 sand02 first stop and V9 setup 10133 geometry.
    # A prompt was not recorded, so simulate no selection and verify only
    # that a camera probe is allowed here, never an interaction.
    t = approach()
    pos = [80946.14, 109426.85, 32784.05]
    center = [80956.742802, 109328.589055, 32781.898115]
    goal = (80944.771494423, 109488.140575817, 32786.085081907)
    path = GroundPath(((goal[0], goal[1]+400, goal[2]), goal), revision=8)
    action = dict(t.action, trigger_radius_cm=200., trigger={"feet_cm":center},
                  aim_xyz_cm=center, setup_id=10133, link_id="SMRapidAscent|10133")
    t.stop["after"]["feet_xyz_cm"] = pos
    t.game.live["pose"]["feet_xyz_cm"] = pos
    hide_prompt_until_turn(t, appear=False)
    t.trip.aim = Mock(return_value=None)
    assert dist(goal[:2], pos[:2]) == pytest.approx(61.3, abs=.1)
    assert dist(center[:2], pos[:2]) == pytest.approx(98.8, abs=.1)
    assert t.trip.walk(path, action) is None
    t.trip.aim.assert_called_once_with(action, probe_origin=pos)
    t.correct.assert_called_once()
    assert not t.game.sent
