"""Task-level interruptions with simulated sessions. No game or input transport."""
from copy import deepcopy
from math import dist
import shutil
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import device_travel as travel
from plans.silver_city.src.services.device_navigation import first_leg
from plans.silver_city.src.services.ground_path import Leg
from plans.silver_city.src.services.navigation_arrival import overrun_path, walk_back
from plans.silver_city.src.services.navigation_interrupt import rejoin_walk
from plans.silver_city.src.services.navigation_planner import NavigationPlanner, _PC_DATA
from test_silver_device_travel import FakeSession, SCOPE, world


START, END = (0., 0., 0.), (2000., 2000., 0.)
CORNER = (2000., 0., 0.)


def route(origin=START, revision=8):
    end = dict(feet_cm=END, surface=1, radius_xy_cm=35., tolerance_z_cm=20.,
               arrival="settled", require_grounded=True)
    walk = dict(kind="walk", length_cm=4000., corridor=[1], corners_cm=[origin, CORNER, END], end=end)
    return dict(**SCOPE, status="ok", route_revision=revision, target=end,
                start=dict(requested_cm=origin, feet_cm=origin, surface=1), segments=[walk])


def scene(pos, *, combat=False):
    state = world(pos)
    state["world"].update(in_combat=combat, instance_id=5)
    return state


@pytest.fixture
def trip():
    game = FakeSession()
    game.live = scene(START)
    game.target = NS(binding=NS(pid=5))
    nav = Mock(info=SCOPE, route_style=None)
    nav.plan.return_value = route()
    nav.locate.side_effect = lambda p, **kw: dict(**SCOPE, status="ok", route_revision=8,
                                                surface=1, feet_cm=list(p))
    nav.local_walk.side_effect = lambda rev, p, traces: dict(
        **SCOPE, status="ok", route_revision=rev, index=0, heights_cm=traces[0][2::3])
    journey = travel.DeviceTravel(game, nav, check=Mock(), check_keys=Mock(), on_event=Mock())
    journey.walk = Mock()
    return journey


@pytest.mark.parametrize("intermediate", [True, False])
def test_coast_past_a_split_or_required_target(trip, intermediate):
    trip.intermediate = intermediate
    beyond = (2000., 2060., 0.)
    def follow(path, action=None):
        end = beyond if trip.walk.call_count == 1 else path.points_cm[-1]
        trip.session.live = scene(end)
        trip.walks.append(dict(path_ok=True, released=True, stationary=True, route_revision=path.revision,
                               after=trip.session.live["pose"]))
    trip.walk.side_effect = follow
    result = trip.run(END)
    assert result["passed_through"] is intermediate
    assert result["error_xy_cm"] == (60 if intermediate else 0)
    assert trip.walk.call_count == (1 if intermediate else 3)
    if not intermediate:
        setup, back = (c.args[0] for c in trip.walk.call_args_list[1:])
        assert setup.points_cm[0] == beyond and setup.points_cm[-1][1] < END[1]
        # A stopped 180-degree start consumes about 1.56 m before
        # the measured ~0.97 m coast. It cannot share that distance.
        assert 250 < END[1] - setup.points_cm[-1][1] < 280
        assert back.points_cm == (setup.points_cm[-1], END)
        assert setup.revision == back.revision == 8
    trip.nav.plan.assert_called_once()


@pytest.mark.parametrize("position,changes", [
    ((2000., 1940., 0.), {}),   # stopped short
    ((2040., 2060., 0.), {}),   # missed sideways
    ((2000., 2060., 30.), {}),  # wrong Z
    ((2000., 2180., 0.), {}),   # outside the short recovery range
    ((2000., 2060., 0.), dict(path_ok=False)),
    ((2000., 2060., 0.), dict(released=False)),
    ((2000., 2060., 0.), dict(stationary=False)),
    ((2000., 2060., 0.), dict(route_revision=7)),
    ((2000., 2060., 0.), dict(after=dict(feet_xyz_cm=END))),  # pushed after stopping
])
def test_only_a_measured_local_overrun_can_skip_a_split(trip, position, changes):
    path, _ = first_leg(route(), trip.nav)
    report = dict(path_ok=True, stationary=True, released=True, route_revision=8,
                  after=dict(feet_xyz_cm=position))
    report.update(changes)
    assert overrun_path(trip.nav, path, report, position) is None
    trip.nav.local_walk.assert_not_called()


def test_blocked_or_stale_return_does_not_authorize_passage(trip):
    path, _ = first_leg(route(), trip.nav)
    p = (2000., 2060., 0.)
    report = dict(path_ok=True, stationary=True, released=True, route_revision=8,
                  after=dict(feet_xyz_cm=p))
    trip.nav.local_walk.side_effect = [dict(status="blocked"),
                                       dict(status="ok", route_revision=7, index=0, heights_cm=[0]*3)]
    for _ in range(2):
        assert overrun_path(trip.nav, path, report, p) is None


def test_setup_never_extends_past_the_beginning_of_a_short_path(trip):
    from plans.silver_city.src.services.ground_path import GroundPath
    path = GroundPath([(2000., 1900., 0.), END], revision=8, includes_start=True)
    p = (2000., 2060., 0.)
    report = dict(path_ok=True, stationary=True, released=True, route_revision=8,
                  after=dict(feet_xyz_cm=p))
    back = overrun_path(trip.nav, path, report, p)
    assert back is not None
    assert walk_back(trip, path, back) is None
    trip.walk.assert_not_called()


def test_intermediate_walk_cannot_authorize_interaction(trip):
    with pytest.raises(ValueError):
        travel.DeviceTravel(trip.session, trip.nav, check=Mock(), intermediate=True, on_arrived=Mock())


def interrupt(trip, *, released=True, code="navigation_combat", pos=(585., 0., 0.)):
    def walk(path, action, **kw):
        if trip.walk.call_count == 1:
            trip.session.live = scene(pos, combat=code == "navigation_combat")
            raise TargetRuntimeError(code, "paused", dict(input_released=released, station_cm=585.,
                                                         blocked_at=pos))
        trip.session.live = scene(END)
    trip.walk.side_effect = walk


def test_reconnect_preserves_revision_and_interacts_once_after_final_stand(trip):
    interrupt(trip)
    calls = []

    def fight(event):
        assert event["input_released"] and event["route_revision"] == 8
        assert event["feet_cm"] == [585., 0., 0.]
        event["target"]["feet_cm"] = None
        calls.append("combat")
        trip.session.live = scene((618., 150., 0.))
        return True

    def interact(receipt):
        assert receipt["stationary"] and receipt["surface"] == 1
        assert receipt["after"]["feet_xyz_cm"] == list(END)
        receipt["target"].clear()
        calls.append("arrived")

    trip.on_combat, trip.on_arrived = fight, interact
    result = trip.run(END)
    assert calls == ["combat", "arrived"] and result["target"]["feet_cm"] == END
    assert trip.nav.plan.call_count == 1 and trip.walk.call_count == 2
    trip.nav.update.assert_not_called()
    trip.nav.local_walk.assert_called_once()
    path = trip.walk.call_args.args[0]
    assert path.revision == 8 and path.points_cm[0] == (618., 150., 0.)
    assert path.points_cm[1][0] > 618.  # Prefer a shallow entry over a perpendicular return.
    assert path.points_cm[-2:] == (CORNER, END) and path.corridor_cm == 120.
    assert len(path.heights_cm) == len(path.points_cm)-1
    assert trip.nav.plan.return_value["start"]["feet_cm"] == START


@pytest.mark.parametrize("enabled,released,code", [
    (False, True, "navigation_combat"), (True, False, "navigation_combat"),
    (True, None, "navigation_combat"), (True, True, "movement_interrupted"),
    (True, True, "input_result_unknown"), (True, True, "motion_target_changed"),
    (True, True, "movement_stalled"), (True, True, "navigation_no_route"),
])
def test_no_implicit_recovery_on_unknown_release_or_external_interrupt(trip, enabled, released, code):
    interrupt(trip, released=released, code=code)
    handler = Mock(return_value=True)
    trip.on_combat = handler if enabled else None
    trip.on_arrived = Mock()
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == code
    handler.assert_not_called()
    trip.on_arrived.assert_not_called()
    trip.nav.update.assert_not_called()
    assert trip.walk.call_count == 1


@pytest.mark.parametrize("change,code", [
    ("decline", "navigation_combat"), ("still_fighting", "navigation_combat"),
    ("unknown", "navigation_state_lost"), ("generation", "navigation_state_lost"),
    ("instance", "navigation_state_lost"), ("world", "navigation_state_lost"),
    ("moving", "navigation_not_ready"), ("manual", "movement_interrupted"),
    ("target", "motion_target_changed"), ("clock", "navigation_state_lost"),
    ("stale", "navigation_state_lost"), ("exception", "drive_expired"),
])
def test_combat_callback_cannot_resume_blindly(trip, change, code):
    interrupt(trip)

    def fight(event):
        if change == "decline":
            return None
        if change == "exception":
            raise TargetRuntimeError("drive_expired", "handler failed")
        state = scene((610., 0., 0.), combat=change == "still_fighting")
        trip.session.live = state
        if change == "generation":
            state["sample"]["generation"] += 1
        if change == "instance":
            state["world"]["instance_id"] += 1
        if change == "target":
            trip.session.target.binding.pid += 1
        if change == "clock":
            trip.session.seq = -20
        if change == "world":
            state["world"]["map_id"] = "elsewhere"
        if change == "unknown":
            state["world"]["in_combat"] = None
        if change == "moving":
            state["stationary"] = False
        if change == "manual":
            trip.check_keys.side_effect = TargetRuntimeError("movement_interrupted", "manual input")
        if change == "stale":
            trip.nav.local_walk.side_effect = None
            trip.nav.local_walk.return_value = dict(**SCOPE, status="discard_stale", route_revision=9)
        return True

    trip.on_combat, trip.on_arrived = Mock(side_effect=fight), Mock()
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == code
    trip.on_combat.assert_called_once()
    trip.on_arrived.assert_not_called()
    trip.nav.update.assert_not_called()
    assert trip.walk.call_count == 1


def test_blocked_connector_only_replans_once_and_stops_on_no_route(trip):
    interrupt(trip)

    def finish(_):
        trip.session.live = scene((600., -100., 0.))
        return True

    trip.on_combat = finish
    trip.nav.local_walk.side_effect = None
    trip.nav.local_walk.return_value = dict(**SCOPE, route_revision=8, status="blocked")
    trip.nav.update.return_value = dict(status="unreachable", reason="no_path")
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == "navigation_no_route"
    trip.nav.update.assert_called_once_with(8, [600., -100., 0.], grounded=True, replan=True)
    assert trip.walk.call_count == 1 and trip.nav.plan.call_count == 1


def test_rejoin_never_jumps_to_a_distant_matching_xy_or_changes_original(trip):
    plan = route()
    original = deepcopy(plan)
    path, _ = first_leg(plan, trip.nav)
    assert rejoin_walk(trip.nav, plan, path, 0., (1900., 0., 0.)) is None
    assert plan == original
    trip.nav.local_walk.assert_not_called()


def test_rejoin_falls_back_to_the_checked_projection_if_diagonal_blocked(trip):
    def check(revision, actual, traces):
        assert len(traces) == 2
        return dict(**SCOPE, status="ok", route_revision=revision, index=1, heights_cm=traces[1][2::3])

    trip.nav.local_walk.side_effect = check
    plan = route()
    path, _ = first_leg(plan, trip.nav)
    result = rejoin_walk(trip.nav, plan, path, 500., (500., 150., 0.))
    assert result.points_cm == ((500., 150., 0.), (500., 0., 0.), CORNER, END)
    assert result.revision == path.revision


def test_recovery_never_hands_off_an_active_device(trip):
    trip.on_combat = Mock()
    error = TargetRuntimeError("navigation_combat", "paused", dict(input_released=True))
    with pytest.raises(TargetRuntimeError) as exc:
        trip.recover_walk(error, {"kind": "SMHook"}, route=route(), previous=scene(START))
    assert exc.value is error
    trip.on_combat.assert_not_called()


def test_stall_passes_a_single_local_constraint_without_republishing_global_route(trip):
    trip.local_avoidance = True
    interrupt(trip, code="movement_stalled")
    assert trip.run(END)["ok"]
    assert trip.walk.call_args.kwargs == dict(blocked_at=(585., 0., 0.))
    assert trip.walk.call_args.args[0].revision == 8
    trip.nav.update.assert_not_called()


def test_repeated_stall_is_not_replayed(trip):
    trip.local_avoidance = True
    trip.walk.side_effect = TargetRuntimeError("movement_stalled", "stuck",
                                              dict(input_released=True, station_cm=0., blocked_at=START))
    with pytest.raises(TargetRuntimeError) as exc:
        trip.run(END)
    assert exc.value.code == "movement_stalled" and trip.walk.call_count == 2
    trip.nav.update.assert_not_called()


def test_control_frame_supplies_blocked_feet_to_only_the_next_traffic_reader(trip, monkeypatch):
    del trip.walk
    trip.local_avoidance = True
    follower = Mock(release=None, line=NS(station=585., error=0.), window=NS(remaining=3415.),
                    return_value=travel.Drive())
    follower.report.return_value = {}
    follower_cls = Mock(return_value=follower)
    traffic = MagicMock()
    traffic.return_value.control.return_value = True
    traffic.return_value.report.return_value = {}
    monkeypatch.setattr(travel, "RouteFollower", follower_cls)
    monkeypatch.setattr("plans.silver_city.src.services.local_traffic.LocalTraffic", traffic)

    def drive(policy, **options):
        trip.session.live = scene((585., 0., 0.))
        policy(trip.session.frame(trip.session.live), 0.)
        if traffic.call_count == 1:
            raise TargetRuntimeError("movement_stalled", "stuck", dict(input_released=True))
        trip.session.live = scene(END)
        return dict(released=True, stationary=True, background=True, system_input=False, after=trip.session.live["pose"])

    trip.session.drive_character = drive
    assert trip.run(END)["ok"]
    assert traffic.call_count == 2 and not traffic.call_args_list[0].kwargs
    assert traffic.call_args.kwargs == {"blocked_at": (585., 0., 0.)}
    assert all("walk_brake" not in call.kwargs for call in follower_cls.call_args_list)


@pytest.mark.parametrize("released", [None, False, "unknown"])
def test_missing_or_invalid_release_receipt_blocks_interaction(trip, released):
    trip.session.drive_character = Mock(return_value=dict(
        released=released, stationary=True, background=True, system_input=False))
    trip.walk.side_effect = lambda *args: trip.drive(Mock())
    trip.on_arrived = Mock()
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == "navigation_unsettled"
    trip.on_arrived.assert_not_called()


def test_wrong_floor_cannot_trigger_interaction(trip):
    trip.walk.side_effect = lambda *args: setattr(trip.session, "live", scene(END))
    trip.on_arrived = Mock()
    trip.nav.locate.side_effect = lambda p, **kw: dict(**SCOPE, status="ok", route_revision=8,
                                                     surface=2 if not kw else 1, feet_cm=p)
    trip.nav.local_walk.side_effect = None
    trip.nav.local_walk.return_value = dict(status="blocked")
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == "navigation_goal_layer"
    trip.on_arrived.assert_not_called()


def test_arrival_callback_error_is_not_retried(trip):
    trip.walk.side_effect = lambda *args: setattr(trip.session, "live", scene(END))
    trip.on_arrived = Mock(side_effect=TargetRuntimeError("input_result_unknown", "interaction"))
    with pytest.raises(TargetRuntimeError) as err:
        trip.run(END)
    assert err.value.code == "input_result_unknown"
    trip.on_arrived.assert_called_once()
    trip.walk.assert_called_once()
    trip.nav.update.assert_not_called()


def test_v7_rejoins_the_riverside_walk_without_changing_its_mesh_revision():
    viewer = _PC_DATA.parents[3] / "map-viewer"
    if not ((_PC_DATA / "navigation-index.json").is_file() and shutil.which("node")
            and (viewer / "node_modules/recast-navigation").is_dir()):
        pytest.skip("Needs the local PC v7 navigation mesh and Recast")
    with NavigationPlanner(data=_PC_DATA, route_style="stable") as nav:
        plan = nav.plan([136702.06, 32734.9, 32117.51], [136625., 30150., 32147.24],
                        grounded=True, capabilities=[])
        path, _ = first_leg(plan, nav)
        leg = Leg.between(*path.points_cm[:2], path.heights_cm[0])
        station = leg.length * .45
        x, y = leg.axis
        for side in (0., 20., -120., 120., 250., 450., 650.):
            candidate = [leg.start[0] + station*x - side*y, leg.start[1] + station*y + side*x,
                         leg.height_at(leg.length - station)]
            actual = nav.locate(candidate)["feet_cm"]
            result = rejoin_walk(nav, plan, path, station, actual)
            if side > 600.:
                assert result is None
            else:
                assert result.revision == path.revision
                assert dist(result.points_cm[0], actual) <= 1.
                assert result.points_cm[-1] == path.points_cm[-1]
        assert nav.locate(path.points_cm[-1])["route_revision"] == plan["route_revision"]
