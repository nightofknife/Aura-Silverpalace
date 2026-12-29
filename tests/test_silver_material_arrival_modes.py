"""Grab-ready ground stops. No live host, game input, or route planner."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import material_collection as mc
from plans.silver_city.src.services import material_routes as routes


POINT = mc.Point(1404003, routes.SAND, (2000, 0, 480), 1, 2, 3)
GOAL = (1550., 0., 0.)
VIEW = (1250., 0., 0.)
START = (0., 0., 0.)


def snap(pos, status="A", count=14):
    return mc.Snapshot(11, (*pos[:2], pos[2]+96), {POINT.item:count}, {POINT.id:status})


def frame(pos=VIEW, speed=150., **kwargs):
    state = dict(pose=dict(feet_xyz_cm=pos), velocity=dict(xyz_cm_s=(speed, 0., 0.)),
                 stationary=False, vertical_trend="level", support=dict(grounded=True, falling=False),
                 quality="ready", world=dict(map_id="SP_OW_Main", in_combat=False),
                 sample=dict(source="live", center_source="player", generation=42, game_time_s=10., read_ms=20),
                 control=dict(context="world",can_move=True,can_look=True,local_pawn=True,
                              player_controlled=True,paused=False,cursor_visible=False))
    return {**state, **kwargs}


@pytest.fixture
def case(monkeypatch):
    sight = NS(point=POINT, grade=Mock(return_value=2))
    goal = routes.Approach(GOAL,1,True)
    guard = NS(pid=12, check_manual_keys=Mock())
    io = NS(navigate=Mock())
    nav = NS(scene=NS(_last=sight), height=192., previous={}, visible=Mock(return_value=True),
             stand=Mock(side_effect=[START,VIEW]), plan=Mock(return_value=(routes.Trip(goal,None,(),1.),None)))
    monkeypatch.setattr(mc, "MaterialNavigator", lambda *a:nav)
    run = mc.MaterialRun(io, None, guard, [POINT], {POINT.item:1}, public_host_pid=20)
    run.first = run.latest = snap(START)
    observe = Mock(return_value=snap(VIEW))
    monkeypatch.setattr(mc, "observe", observe)
    grab = Mock()
    grab.return_value.run.return_value = "bag_increased"
    monkeypatch.setattr(mc,"Grab",grab)
    nav.travel = lambda trip,start: run.movement.ground(None,trip.goal.feet,timeout_ms=5000,on_event=None)
    return NS(run=run, nav=nav, io=io, sight=sight, goal=goal, observe=observe, grab=grab)


def predicate(case):
    case.run.active = POINT,14
    case.run.approach = case.goal
    return case.run._grab_arrival(POINT,case.goal).predicate


def test_moving_view_uses_only_preloaded_sight_and_checks_coast(case):
    ready = predicate(case)
    assert ready(frame()) is True
    assert case.sight.grade.call_count == 2
    coast, height = case.sight.grade.call_args.args
    assert height==192. and 90 < coast[0]-VIEW[0] < 120
    case.sight.grade.side_effect = [2, 0]  # An occluded stop is unsafe even with a clear current view.
    assert ready(frame()) is False
    case.nav.visible.assert_not_called()
    case.observe.assert_not_called()
    case.nav.stand.assert_not_called()
    case.io.navigate.assert_not_called()
    case.grab.assert_not_called()


@pytest.mark.parametrize("state", [
    frame((1250.,0.,70.)),                     # Wrong approach layer
    frame((1250.,0.,300.)),                    # Too low for remote grab
    frame((300.,0.,0.)),                       # Out of range
    frame((880.,0.,0.)),                       # Barely within range, no braking margin
    frame((1950.,0.,0.)),                      # Too close horizontally
    frame((1800.,0.,0.),speed=150.),           # Coast exceeds pitch limit
    frame((950.,0.,0.),speed=-150.),           # Coast exits reach
    frame(support={"grounded":False}),
    frame(pose=dict(feet_xyz_cm=VIEW, character_xyz_cm=(*VIEW[:2],155.))),
    frame(vertical_trend="rising"),
    frame(velocity=None),
    frame((float("nan"),0.,0.)),
])
def test_no_moving_shortcut_with_invalid_pose_or_coast(case, state):
    assert predicate(case)(state) is False
    case.sight.grade.assert_not_called()


def test_stopped_view_needs_no_velocity_or_extra_coast_margin(case):
    ready = predicate(case)
    case.sight.grade.return_value = 1
    assert ready(frame()) is False
    assert ready(frame((880.,0.,0.),stationary=True,velocity=None)) is True
    case.sight.grade.return_value = 0
    assert ready(frame(stationary=True,velocity=None)) is False
    case.run.latest = snap(VIEW,"D")
    case.sight.grade.return_value = 3
    assert ready(frame()) is False


def test_no_grab_condition_for_contact_retry_missing_or_foreign_cache(case):
    assert case.run._grab_arrival(POINT,routes.Approach(GOAL,1,False)) is None
    case.run.retrying_stance = True
    assert case.run._grab_arrival(POINT,case.goal) is None
    case.run.retrying_stance = False
    case.sight.point = mc.Point(1404009,POINT.item,POINT.xyz,1,2,3)
    assert case.run._grab_arrival(POINT,case.goal) is None
    del case.nav.scene
    assert case.run._grab_arrival(POINT,case.goal) is None


@pytest.mark.parametrize("status,visible,result", [
    ("A", True, "bag_increased"), ("A", False, "arrival_occluded"), ("C", True, "instance_changed")])
def test_visit_rechecks_after_release_and_forgets_condition(case,status,visible,result):
    seen = []
    case.observe.return_value = snap(VIEW,status)
    case.nav.visible.side_effect = [True,visible]
    def travel(nav,goal,**options):
        arrival = options["arrival"]
        seen.append(arrival)
        assert arrival.matches(frame(),goal) is True
        assert not arrival.matches(frame(world=dict(map_id="SP_OW_Main",in_combat=True)),goal)
        case.observe.assert_not_called()
        case.grab.assert_not_called()
        options["on_event"](dict(stage="walk_end", report=dict(stationary=True, released=True,
            background=True,system_input=False,after={"feet_xyz_cm":VIEW})))
        return dict(ok=True,stationary=True,background=True,system_input=False)
    case.io.navigate.side_effect = travel
    assert case.run.visit(POINT,case.run.first.position,0) == result
    assert case.run.movement.final_arrival is None
    assert seen[0].predicate(frame()) is False
    assert case.grab.return_value.run.called == (result=="bag_increased")


def test_cancellation_clears_hint_without_starting_a_grab(case):
    case.io.navigate.side_effect = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        case.run.visit(POINT,case.run.first.position,0)
    assert case.io.navigate.call_args.kwargs["arrival"].predicate(frame()) is False
    assert case.run.movement.final_arrival is None
    case.grab.assert_not_called()
