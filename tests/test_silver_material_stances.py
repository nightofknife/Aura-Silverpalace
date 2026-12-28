"""Recheck blocked endpoints against real PC positions without opening the game."""
from math import dist
from shutil import which
from types import SimpleNamespace

import pytest

from plans.silver_city.src.services import material_collection as m, material_routes as routes
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.local_obstacles import Obstacle, contact_detail
from plans.silver_city.src.services.material_preview import plan_options
from plans.silver_city.src.services.material_stances import BlockedStance
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION, FastestPlanner


CENTER = (132074.999998, 63966.999997, 33019.988397)
EXTENT = (290.122976, 300.167151, -169.942012, 169.942012)
BLOCKED = (131963.00049, 64271.997, 32987.9974)
START = (131914.345876, 64533.263252, 32988.827242)


def contact(*, speed=0, state="stationary", yaw=0., source="public_world_aabb"):
    body = Obstacle("object", (1, 1), EXTENT, ((*CENTER, yaw),)*3, speed, False, 0.,
                    (0., 0., 0.), "box", "BP_InteractableActorCollectable_PersistenceWoodBox_C", source)
    scene = dict(player=dict(feet_cm=START, radius_cm=42., half_height_cm=96.),
                 components=[dict(component_id="box", motion=dict(state=state))])
    return contact_detail([body], scene, "box", SimpleNamespace(points_cm=[START, BLOCKED], radius_cm=35.))


@pytest.mark.parametrize("kwargs", [{"speed": 1.}, {"state": "new"}, {"state": "moving"},
                                   {"source": "mesh_simple_box"}, {"yaw": 40.}])
def test_never_treat_motion_unknown_or_rotated_as_a_stationary_box(kwargs):
    assert BlockedStance.from_contact(BLOCKED, 192., contact(**kwargs)) is None


def test_exclude_both_old_approaches_but_not_other_floors_or_intermediate_stops():
    receipt = contact()
    box = BlockedStance.from_contact(BLOCKED, 192., receipt)
    assert box.margin(BLOCKED, 192.) == pytest.approx(-75.17, abs=.1)
    assert box.margin((132143, 64272, 32988), 192.) < 0
    assert box.margin((131936, 64379, 32988), 192.) > 25
    assert box.margin((131963, 64272, 33988), 192.) > 0
    assert BlockedStance.from_contact(START, 192., receipt) is None
    assert BlockedStance.from_contact(BLOCKED, 192., dict(receipt, extent_cm=(1, 2))) is None
    assert BlockedStance.from_contact(BLOCKED, 192., dict(receipt, center_cm=[1, 2, float("nan")])) is None


def test_blocked_contact_replans_only_after_release_and_never_turns_into_a_grab():
    point = m.Point(88, m.SNAIL, (*BLOCKED[:2], BLOCKED[2]+96), 1, 1, 1)
    trip = routes.Trip(routes.Approach(BLOCKED, 1, False), None, (), 2.)
    def blocked(*args):
        raise m.TargetRuntimeError("navigation_traffic_blocked", "occupied", dict(
            reason="occupied_goal", contact=contact(), input_released=True))
    run = m.MaterialRun.__new__(m.MaterialRun)
    run.first = m.Snapshot(1, START, {point.item: 1}, {88: "A"})
    run.guard = SimpleNamespace(check_manual_keys=lambda: None)
    run.navigator = SimpleNamespace(previous={}, height=192., stand=lambda: START,
                                    plan=lambda *a: (trip, None), travel=blocked)
    assert run.visit(point, START, 0) == "blocked_stance"
    assert isinstance(run.navigator.previous[88], BlockedStance)
    assert run.active is None


def test_recheck_the_local_stance_first_without_exceeding_attempt_limit(monkeypatch):
    monkeypatch.setattr(m, "sleep", lambda s: None)
    points = [m.Point(i, m.SNAIL, (i, 0, 0), 1, 1, 1) for i in (1, 2)]
    first = m.Snapshot(1, (0, 0, 0), {m.SNAIL: 8}, {1: "A", 2: "A"})
    seen = []
    def visit(point, origin, attempt):
        seen.append((point.id, attempt))
        return "blocked_stance"
    r = m.harvest(points, {m.SNAIL: 1}, lambda: first, visit)
    assert not r["complete"] and seen == [(1, 0), (1, 1), (2, 0), (2, 1)]


@pytest.mark.skipif(not which("node") or not (DEFAULT_PC_NAVIGATION / "navigation-index.json").is_file(),
                    reason="Requires the local PC V9 package and its offline Node worker")
def test_v9_sand_1404003_has_an_open_walkable_side_after_occupied_goal():
    p = next(point for point in m.catalog() if point.id == 1404003)
    box = BlockedStance.from_contact(BLOCKED, 192., contact())
    guard = SimpleNamespace(check=lambda: None, check_manual_keys=lambda: None)
    with FastestPlanner(actor=FixedWalker(), rollout_workers=0) as nav:
        planner = routes.MaterialNavigator(None, nav, guard)
        planner.height, planner.pins = 192., {}
        planner.previous[p.id] = box
        plan, reason = planner.plan(p, START)
        assert reason is None and plan.pin is None and not plan.links and plan.goal.remote
        x, y, z = plan.goal.feet
        assert dist(plan.goal.feet, START) < 200
        assert box.margin(plan.goal.feet, 192.) >= 25
        for dx, dy in ((0, 0), (25, 0), (-25, 0), (0, 25), (0, -25)):
            assert planner.visible(p, (x+dx, y+dy, z))
            assert routes.in_reach((x+dx, y+dy, z+96), p.xyz)
        result = nav.plan(START, plan.goal.feet, **plan_options((), ()))
        assert result["status"] == "ok" and result["motion"]["predicted_arrival"]
