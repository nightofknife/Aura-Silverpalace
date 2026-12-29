"""Exercise V9 ground ownership and device handoff without opening a game or host."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_movement as mm, material_routes as routes
from plans.silver_city.src.services import material_collection as collection
from plans.silver_city.src.services.material_collection import MaterialRun
from plans.silver_city.src.services.ground_path import GroundPath


GOAL = (200., 0., 42.)
START = (0., 0., 42.)
STOP = dict(ok=True, stationary=True, background=True, system_input=False)
LINK = "SMRapidAscent|special:a:110093:trigger|special:a:110093:target"


def setup_trip():
    guard = SimpleNamespace(pid=40, stop=object(), check=Mock(), check_manual_keys=Mock(),
                            service={"generation": 321})
    base = SimpleNamespace(navigate=Mock(return_value=dict(STOP)), fast_travel=Mock(return_value=dict(STOP)),
                           fast_travel_points=Mock(), target=SimpleNamespace(binding=SimpleNamespace(pid=40)))
    movement = mm.MaterialMovement(base, guard, host_pid=58)
    runner = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    runner.nav = SimpleNamespace(info={"mesh_revision": "test"}, _data="example", character="Munin")
    runner.guard, runner.session, runner.hooks = guard, movement, None
    runner.rejected = {}
    runner.access = SimpleNamespace(observed=set())
    return base, movement, runner


def test_walk_is_public_with_combat_and_traffic_and_has_no_gait_override():
    base, movement, runner = setup_trip()
    received = []
    def walk(nav, goal, **options):
        assert nav is runner.nav and goal == GOAL
        options["on_event"](dict(stage="start", state={"sample": {"generation": 9}}))
        return dict(STOP)
    base.navigate.side_effect = walk
    runner._walk(GOAL, on_event=received.append)
    opts = base.navigate.call_args.kwargs
    assert opts.pop("on_event")
    assert opts == dict(public_host_pid=58, fast_travel=False, devices=(), max_transfers=0,
                        local_avoidance=True, auto_combat=True, timeout_ms=300000, record=False)
    assert received[0]["stage"] == "start" and movement.epoch == 9
    assert runner.guard.service["generation"] == 321


@pytest.mark.parametrize("field,value", [("ok", False), ("stationary", False), ("system_input", True),
                                          ("background", False), ("passed_through", True)])
def test_passage_or_uncertain_stop_is_rejected(field, value):
    base, _, runner = setup_trip()
    base.navigate.return_value[field] = value
    with pytest.raises(TargetRuntimeError) as error:
        runner._walk(GOAL)
    assert error.value.code == "material_stop"
    base.navigate.assert_called_once()


def test_host_rejection_cannot_switch_transport_or_retry():
    base, _, runner = setup_trip()
    base.navigate.side_effect = TargetRuntimeError("public_host_rejected", "refused")
    with pytest.raises(TargetRuntimeError, match="refused"):
        runner._walk(GOAL)
    base.navigate.assert_called_once()
    assert base.navigate.call_args.kwargs["public_host_pid"] == 58


def test_stop_button_interrupts_planning_before_new_window_checks():
    from packages.aura_core.scheduler.operation_scope import OperationScope
    from plans.silver_city.src.services.drive_input import WindowDrive
    guard = WindowDrive.__new__(WindowDrive)
    guard.scope = OperationScope(cancel_check=lambda: True)
    assert guard.scope.run_control is None
    with pytest.raises(TargetRuntimeError) as error:
        guard.check_manual_keys()
    assert error.value.code == "movement_interrupted"


@pytest.mark.parametrize("field,value", [("stationary", False), ("system_input", True), ("background", False),
                                          ("handoff", True), ("released", False), ("released", None)])
def test_bag_reads_only_happen_after_released_stops(field, value):
    base, movement, runner = setup_trip()
    movement.on_stop = Mock()
    def drive(nav, goal, **kwargs):
        emit = kwargs["on_event"]
        report = dict(STOP, released=True)
        report[field] = value
        emit(dict(stage="sample", report=dict(STOP, released=True)))
        emit(dict(stage="walk_end", report=report))
        movement.on_stop.assert_not_called()
        emit(dict(stage="walk_end", report=dict(STOP, released=True)))
        return dict(STOP)
    base.navigate.side_effect = drive
    runner._walk(GOAL)
    movement.on_stop.assert_called_once()


@pytest.mark.parametrize("quota,flag,delta,stop", [(0, "D", 1, True), (0, "C", 0, False),
                                                    (0, "A", 1, False), (1, "A", 2, True),
                                                    (4, "C", 1, True), (4, "A", 1, False)])
def test_walk_up_does_not_repark_after_confirmed_pickup(monkeypatch, quota, flag, delta, stop):
    base, movement, runner = setup_trip()
    pt = collection.Point(1123105, collection.SNAIL, (200, 0, 138), 1, 2, 3)
    run = MaterialRun.__new__(MaterialRun)
    run.guard, run.navigator, run.points, run.data = runner.guard, runner, [pt], b""
    run.targets = {pt.item: quota}
    run.first = run.latest = collection.Snapshot(6, (0, 0, 138), {pt.item: 11}, {pt.id: "A"})
    runner.plan = Mock(return_value=(routes.Trip(routes.Approach(GOAL, 1, False), None, (), 3.), None))
    runner.stand, runner.previous = Mock(side_effect=[START, GOAL]), {}
    current = collection.Snapshot(6, pt.xyz, {pt.item: 11+delta}, {pt.id: flag})
    monkeypatch.setattr(collection, "observe", lambda *_: current)
    movement.on_stop = run._after_walk
    correction = Mock()
    def drive(nav, goal, **kw):
        kw["on_event"](dict(stage="walk_end", report=dict(STOP, released=True)))
        correction()
        return dict(STOP)
    base.navigate.side_effect = drive
    result = run.visit(pt, START, 0)
    assert (result == "picked") == stop
    assert correction.call_count == int(not stop)
    assert run.active is None and run.latest == current
    assert run.edge_position == (pt.xyz if delta else None)


def test_occupied_goal_excludes_the_stance_only_after_confirmed_release():
    _, _, runner = setup_trip()
    trip = routes.Trip(routes.Approach(GOAL, 1, False), None, (), 4)
    runner.plan = Mock(return_value=(trip, None))
    runner.stand = Mock(return_value=START)
    runner.previous = {}
    runner.travel = Mock(side_effect=TargetRuntimeError(
        "navigation_traffic_blocked", "blocked", {"reason": "occupied_goal", "input_released": True}))
    run = MaterialRun.__new__(MaterialRun)
    run.navigator, run.guard = runner, runner.guard
    point = SimpleNamespace(id=8, item=41030001)
    run.first = SimpleNamespace(bag={point.item: 0})
    run.targets = {point.item: 1}
    assert run.visit(point, START, 0) == "navigation_traffic_blocked"
    assert runner.previous == {8: GOAL}
    runner.travel.side_effect = TargetRuntimeError(
        "navigation_traffic_blocked", "unknown", {"reason": "occupied_goal"})
    with pytest.raises(TargetRuntimeError, match="unknown"):
        run.visit(point, START, 1)
    assert runner.stand.call_count == 3


def test_new_scene_cannot_drive_after_a_stale_stance():
    base, movement, runner = setup_trip()
    movement.epoch = 71
    def reject(nav, goal, **options):
        options["on_event"]({"stage": "start", "state": {"sample": {"generation": 72}}})
        pytest.fail("Unexpected command in a new scene")
    base.navigate.side_effect = reject
    with pytest.raises(TargetRuntimeError) as error:
        runner._walk(GOAL)
    assert error.value.code == "material_session" and movement.epoch == 71
    base.navigate.assert_called_once()


@pytest.mark.parametrize("offset,off_mesh,recover", [(0, True, True), (100, True, False), (0, False, False)])
def test_next_visit_uses_actual_feet_once_after_confirmed_edge_credit(monkeypatch, offset, off_mesh, recover):
    from plans.silver_city.src.services import material_reentry
    run = MaterialRun.__new__(MaterialRun)
    start = (154807., 18479., 31340.)
    measured = (154752., 18466., 31340.)
    item = 41030001
    point = collection.Point(1103011, item, (154994, 17571, 31338), 1, 2, 3)
    guard = SimpleNamespace(check_manual_keys=Mock())
    nav = SimpleNamespace(locate=Mock(return_value=dict(status="outside_coverage" if off_mesh else "ok")))
    runner = SimpleNamespace(height=192., guard=guard, session=object(), stand=Mock(return_value=start),
                             nav=nav, previous={}, plan=Mock(return_value=(None, "navigation_no_route")))
    run.navigator, run.guard, run.moved = runner, guard, True
    run.edge_position = (start[0]+offset, start[1], start[2]+96)
    step = Mock(return_value=measured)
    monkeypatch.setattr(material_reentry, "recover", step)
    assert run.visit(point, start, 0) == "navigation_no_route"
    runner.plan.assert_called_once_with(point, measured if recover else start)
    assert run.edge_position is None
    run.visit(point, start, 1)
    assert step.call_count == int(recover)


def test_public_ascent_stops_outside_body_and_keeps_full_walk_tolerance():
    import time
    journey = mm._MaterialTransfers.__new__(mm._MaterialTransfers)
    journey.check_keys, journey.ground_nav, journey.listener = Mock(), object(), None
    journey.movement = SimpleNamespace(ground=Mock(return_value=STOP))
    journey.deadline, journey.walks = time.monotonic() + 10, []
    action = dict(kind="SMRapidAscent", aim_xyz_cm=(400., 0., 15.), trigger_radius_cm=200.,
                  trigger={"feet_cm": (400., 0., 0.)})
    path = GroundPath([(0., 0., 0.), (280., 0., 0.)], allow_grade=True, revision=8,
                      heights_cm=((0.,) * 13,))
    journey.walk(path, action)
    assert journey.movement.ground.call_args.args[1] == (240., 0., 0.)
    assert path.points_cm[-1] == (280., 0., 0.)


def test_adjacent_ascent_checks_prompt_before_another_stride(monkeypatch):
    journey = mm._MaterialTransfers.__new__(mm._MaterialTransfers)
    actual = (57689.833183, 99572.279762, 34363.153317)
    action = dict(kind="SMRapidAscent", aim_xyz_cm=(57672.648442, 99417.614212, 34360.971762),
                  trigger_radius_cm=200., trigger={"feet_cm": (57672., 99418., 34362.)})
    path = SimpleNamespace(points_cm=(actual, (57575.989, 99488.720, 34362.)))
    journey.check_keys = Mock()
    journey.stand = Mock(return_value={"pose": {"feet_xyz_cm": actual}})
    journey.aim = Mock(return_value={"selected": "confirmed"})
    journey.movement = Mock()
    monkeypatch.setattr(mm, "controlled", lambda state: True)
    assert journey.walk(path, action) is journey.aim.return_value
    journey.stand.assert_called_once_with(action)
    journey.aim.assert_called_once_with(action)
    journey.movement.ground.assert_not_called()


def test_public_epoch_is_bound_until_confirmed_teleport(monkeypatch):
    base, movement, runner = setup_trip()
    host = SimpleNamespace(pid=58, game_pid=40, epoch=12)
    owner = SimpleNamespace(host=host)
    opening = Mock(side_effect=lambda *a: nullcontext(owner))
    monkeypatch.setattr(mm, "public_drive", opening)
    states = [{"pose": {"feet_xyz_cm": START, "character_xyz_cm": (0., 0., 138.)},
               "sample": {"generation": 12}, "world": {"in_combat": False}}] * 3
    sampler = SimpleNamespace(stream=lambda **kw: iter(states))
    monkeypatch.setattr(mm.PublicGroundSession, "motion_sampler", lambda self: sampler)
    monkeypatch.setattr(routes, "controlled", lambda state: True)
    assert runner.stand() == START and runner.height == 192
    opening.assert_called_once_with(base, runner.guard.stop, 58, 20)
    host.epoch = 13
    with pytest.raises(TargetRuntimeError) as error:
        runner.stand()
    assert error.value.code == "material_session"
    base.fast_travel.return_value = dict(STOP, stationary=False)
    with pytest.raises(TargetRuntimeError):
        movement.fast_travel(runner.nav, 1)
    assert movement.epoch == 12
    base.fast_travel.return_value = dict(STOP)
    movement.fast_travel(runner.nav, 1)
    states[0]["sample"]["generation"] = 13
    assert runner.stand() == START and movement.epoch == 13
    host.pid = 59
    with pytest.raises(TargetRuntimeError):
        runner.stand()


def test_ordered_device_trip_uses_stand_off_and_preserves_outer_revision(monkeypatch):
    base, movement, runner = setup_trip()
    ordered = SimpleNamespace(info=runner.nav.info, route_style="fastest", bind_actor=Mock())
    factory = Mock(return_value=nullcontext(ordered))
    monkeypatch.setattr(mm, "FastestPlanner", factory)
    stance = (80., 0., 42.)
    def drive(trip, goal, *, via_devices):
        assert goal == GOAL and via_devices == (LINK,)
        assert trip.nav is ordered and trip.options["capabilities"] == ["SMRapidAscent"]
        assert trip.options["rapid_ascents"] == "estimated" and trip.allowed == {LINK}
        assert trip.walk(SimpleNamespace(points_cm=(START, stance)), {"aim_xyz_cm": GOAL}) is None
        assert trip.walk(SimpleNamespace(points_cm=(stance, GOAL))) is None
        return dict(STOP)
    monkeypatch.setattr(mm._MaterialTransfers, "run", drive)
    runner._walk(GOAL, (LINK,))
    assert isinstance(factory.call_args.kwargs["actor"], mm.FixedWalker)
    assert [call.args for call in base.navigate.call_args_list] == [(runner.nav, stance), (runner.nav, GOAL)]
    for call in base.navigate.call_args_list:
        assert call.kwargs["public_host_pid"] == 58 and call.kwargs["devices"] == ()
        assert call.kwargs["auto_combat"] and call.kwargs["local_avoidance"]
        assert "via_devices" not in call.kwargs
    assert not base.fast_travel.called


def test_failed_prediction_can_change_pin_before_movement(monkeypatch):
    base, _, runner = setup_trip()
    runner.pins = {5: (900., 0., 42.), 7: (820., 0., 42.)}
    runner.previous, runner.contact_attempted = {}, set()
    goal = routes.Approach(GOAL, 1, False)
    runner.candidates = Mock(return_value=([goal], None))
    def choose(nav, candidates, start, pins, access, check, **options):
        return routes.Trip(goal, next(iter(pins)), (), 15.), None
    monkeypatch.setattr(routes, "choose", choose)
    check = Mock(side_effect=[None, routes.Trip(goal, 7, (), 18.)])
    monkeypatch.setattr(routes, "preflight", check)
    trip, why = runner.plan(SimpleNamespace(id=9), START)
    assert not why and trip.pin == 7 and runner.pins.keys() == {5, 7}
    assert [call.args[2] for call in check.call_args_list] == list(runner.pins.values())
    base.navigate.assert_not_called()
    base.fast_travel.assert_not_called()


def test_a_failed_device_pair_can_take_a_different_connection_from_same_pin():
    second = "SMFP|special:a:110046|A_to_B"
    other = "SMHook|special:a:20019|type2"
    calls = []

    def preview(start, goal, **options):
        banned = options.get("disabled", [])
        calls.append(banned)
        if second in banned:
            return {"status": "temporarily_blocked"}
        links = [other if LINK in banned else LINK, second]
        return dict(status="ok", preview=True, estimated_seconds=2, links=links)

    nav = SimpleNamespace(locate=lambda p: {"region": 1}, preview=preview)
    access = SimpleNamespace(modes=lambda *_: tuple(routes.MODES), devices=tuple(routes.MODES),
                             permits=lambda *_: True)
    goal = routes.Approach(GOAL, 8, False)
    cache = {}
    def choose(failed):
        return routes.choose(nav, [goal], START, {}, access, lambda: None,
                             previews=cache, failed_walks=failed)[0]
    assert choose(set()).links == (LINK, second)
    assert choose({(LINK, second, None)}).links == (other, second)
    assert calls == [[], [second], [LINK]]
