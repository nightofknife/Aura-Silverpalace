"""Only confirmed terminal stops can skip pickup corrections. No live input in these tests."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import material_collection as mc
from plans.silver_city.src.services import material_movement as movement
from plans.silver_city.src.services import material_routes as routes

SAND = routes.SAND
START = (0., 0., 0.)
GOAL = (2400., 0., 0.)
POINT = mc.Point(1404009, SAND, (2800, 0, 490), 1, 2, 3)
STOP = dict(ok=True, stationary=True, background=True, system_input=False, released=True)


def snap(point, pos, count=10, flag="A"):
    return mc.Snapshot(1, (*pos[:2], pos[2]+96), {point.item: count}, {point.id: flag})


@pytest.fixture
def setup(monkeypatch):
    def make(point=POINT, stop=(2090., 0., 0.), *, remote=True, visible=True, released=True):
        guard = SimpleNamespace(pid=1, check_manual_keys=Mock(), check=Mock(), service={"generation": 11})
        io = SimpleNamespace(navigate=Mock(), fast_travel=Mock(return_value=STOP))
        driver = movement.MaterialMovement(io, guard, host_pid=10)
        nav = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
        nav.guard, nav.session, nav.height = guard, driver, 192.
        nav.hooks, nav.access, nav.nav = None, SimpleNamespace(observed=set()), object()
        nav.previous = {}
        nav.visible = Mock(return_value=visible)
        nav.stand = Mock(side_effect=[START, stop])
        trip = routes.Trip(routes.Approach(GOAL, 1, remote), None, (), 2.5)
        nav.plan = Mock(return_value=(trip, None))
        monkeypatch.setattr(mc, "MaterialNavigator", lambda *a: nav)
        monkeypatch.setattr(mc, "MaterialMovement", lambda *a, **kw: driver)
        run = mc.MaterialRun(io, nav.nav, guard, [point], {point.item: 1})
        run.first = run.latest = snap(point, START)
        current = snap(point, stop)
        monkeypatch.setattr(mc, "observe", lambda *_: current)
        grab = Mock()
        grab.return_value.run.return_value = "bag_increased"
        monkeypatch.setattr(mc, "Grab", grab)
        correction = Mock()
        def walk(nav, goal, **kw):
            report = dict(STOP, after={"feet_xyz_cm":stop}, released=released)
            kw["on_event"](dict(stage="walk_end", report=report))
            correction()
            return STOP
        io.navigate.side_effect = walk
        return SimpleNamespace(run=run, driver=driver, nav=nav, io=io, trip=trip,
                               grab=grab, correction=correction, current=current)
    return make


def test_usable_view_short_circuits_reparking_and_rechecks_before_grab(setup):
    test = setup()
    assert test.run.visit(POINT, START, 0) == "bag_increased"
    test.correction.assert_not_called()
    test.io.navigate.assert_called_once()
    test.grab.return_value.run.assert_called_once_with(test.io)
    assert test.nav.visible.call_count == 2
    assert test.run.active is None and test.run.approach is None


@pytest.mark.parametrize("reason", ["low", "occluded", "far", "too_close", "wrong_center", "lost_release"])
def test_unconfirmed_or_unusable_stop_does_not_skip_correction(setup, reason):
    stop = dict(low=(2040.,0.,300.), far=(600.,0.,0.), too_close=(2780.,0.,0.)).get(reason, (2080.,0.,0.))
    test = setup(stop=stop, visible=reason!="occluded", released=reason!="lost_release")
    if reason == "wrong_center":
        test.current.position = (2050., 0., 96.)
    test.run.visit(POINT, START, 0)
    test.correction.assert_called_once()
    if reason not in ("wrong_center", "lost_release"):
        test.grab.assert_not_called()


def test_no_grab_if_view_changes_after_shortcut(setup):
    test = setup()
    test.nav.visible.side_effect = [True, False]
    assert test.run.visit(POINT, START, 0) == "arrival_occluded"
    test.correction.assert_not_called()
    test.grab.assert_not_called()


def test_failed_stance_can_move_on_retry_instead_of_trying_same_view(setup):
    test = setup()
    test.nav.previous[POINT.id] = (2090., 0., 0.)
    test.nav.stand.side_effect = [(2090.,0.,0.), GOAL]
    assert test.run.visit(POINT, test.current.position, 1) == "bag_increased"
    test.correction.assert_called_once()
    test.io.navigate.assert_called_once()


def test_no_terminal_shortcut_on_device_approach(setup):
    test = setup()
    test.driver.on_stop = Mock()
    test.driver.on_final_stop = Mock()
    test.driver.ground(test.nav.nav, GOAL, timeout_ms=5000, on_event=None, final=False)
    test.driver.on_stop.assert_called_once()
    test.driver.on_final_stop.assert_not_called()
    test.correction.assert_called_once()


@pytest.mark.parametrize("distance,correct", [(75,False), (160,True)])
def test_contact_shortcut_is_not_a_pickup_receipt_or_permission_to_grab(setup, distance, correct):
    pt = mc.Point(2, mc.SNAIL, (2400,0,96),1,2,3)
    test = setup(point=pt, stop=(2400.-distance,0.,0.), remote=False)
    assert test.run.visit(pt, START, 0) == "contact_pending"
    assert test.correction.called is correct
    test.grab.assert_not_called()


def test_real_landing_with_view_skips_another_walk_but_not_a_link(setup):
    test = setup()
    test.nav.stand.side_effect = [(2130.,0.,0.)]
    test.run.active = POINT, 10
    test.run.approach = test.trip.goal
    test.nav._walk = Mock()
    test.nav.travel(routes.Trip(test.trip.goal, 11, (), 3), START)
    test.io.fast_travel.assert_called_once()
    test.nav._walk.assert_not_called()
    test.nav.travel(routes.Trip(test.trip.goal, None, ("SMHook|1",), 3), (2130.,0.,0.))
    test.nav._walk.assert_called_once()


def test_one_ordered_worker_per_harvest_closed_on_interrupt(setup, monkeypatch):
    test = setup()
    opened, closed = [], []
    @contextmanager
    def worker(*args, **kw):
        item = object()
        opened.append(item)
        try:
            yield item
        finally:
            closed.append(item)
    monkeypatch.setattr(movement, "FastestPlanner", worker)
    nav = SimpleNamespace(_data="v9", character="current")
    with pytest.raises(KeyboardInterrupt), test.driver.harvest():
        assert not opened
        for _ in range(2):
            with test.driver._device_planner(nav) as shared:
                assert shared is opened[0]
        assert not closed
        raise KeyboardInterrupt
    assert len(opened)==1 and closed==opened and test.driver._ordered is None


def test_idle_planning_reuses_stand_only_with_matching_fresh_centre(setup, monkeypatch):
    test = setup()
    now = [0.]
    monkeypatch.setattr(mc,"monotonic",lambda:now[0])
    test.nav.stand.side_effect = [START] * 4
    test.nav.plan.return_value = None, "navigation_no_route"
    for stamp, pos in ((0,(0,0,96)),(.5,(0,0,96)),(1.1,(0,0,96)),(1.2,(1,1,96))):
        now[0] = stamp
        assert test.run.visit(POINT, pos, 0)=="navigation_no_route"
    assert test.nav.stand.call_count == 3 and test.nav.plan.call_count == 4


def test_prioritize_nearby_then_proven_walk_but_do_not_skip_other_sand(monkeypatch):
    points = [mc.Point(i, SAND, (x,0,0),1,2,3)
              for i,x in ((99, 100), (100,2000), (1404009,22000), (1411001,15000))]
    snap0 = mc.Snapshot(1, START, {SAND:10}, {p.id:"A" for p in points})
    seen = []
    def visit(p, origin, attempt):
        seen.append((p.id,attempt))
        return "prediction_deferred" if not attempt else "navigation_no_route"
    monkeypatch.setattr(mc,"sleep",lambda _: pytest.fail("No credit expected"))
    report = mc.harvest(points, {SAND:1}, lambda:snap0, visit)
    assert seen == [(i,n) for n in (0,1) for i in (99,1404009,1411001,100)]
    assert not report["complete"]


def test_early_credit_stops_polling_in_110ms(monkeypatch):
    sleeps = []
    monkeypatch.setattr(mc,"sleep",sleeps.append)
    states = iter([snap(POINT,START), snap(POINT,GOAL), snap(POINT,GOAL), snap(POINT,GOAL,11,"C")])
    report = mc.harvest([POINT],{SAND:1},states.__next__,lambda *_:"contact_pending")
    assert report["complete"] and sum(sleeps)==pytest.approx(.11)
