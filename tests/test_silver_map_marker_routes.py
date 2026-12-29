"""Offline guide planning. No running game, movement service or input channel."""
from math import dist

import pytest

from plans.silver_city.src.services import map_marker_routes as routes, material_routes
from plans.silver_city.src.services.fast_travel import Pin


ORIGIN = [0, 0, 0]
GOAL = [50500, 0, 0]
TARGET = dict(world_id=100, uid="pickups/100/123", xyz_cm=[50500, 0, 85])
PIN = Pin(11112401, 100001001001, "莫戈街", "临河区", (49100, 0, 12),
          True, (49000, 0, 94), -80).summary()


class Mesh:
    info = dict(map_id="SP_OW_Main")

    def __init__(self):
        self.plans = []
        self.previews = []
        self.blocked = set()

    def surfaces(self, xyz, **opts):
        x, y, z = xyz
        if abs(z) > opts["snap_z_cm"]:
            return dict(status="outside_coverage")
        return dict(status="ok", candidates=[dict(feet_cm=[x, y, 0], surface=1,
                                                  offset_cm=[0, 0, -z], region=1)])

    def locate(self, xyz):
        return dict(status="ok", surface=1, region=1, feet_cm=xyz)

    def preview(self, start, end, **opts):
        self.previews.append(start)
        if start[0] in self.blocked:
            return dict(status="unreachable")
        return dict(status="ok", preview=True, links=[], estimated_seconds=dist(start, end) / 450)

    def plan(self, start, end, **opts):
        self.plans.append(start)
        return dict(status="ok", segments=[dict(kind="walk", corners_cm=[list(start), list(end)])],
                    estimated_seconds=dist(start, end) / 450)


@pytest.fixture
def mesh(monkeypatch):
    monkeypatch.setattr(material_routes, "components", lambda info, refs: ({1: 1}, {}))
    return Mesh()


def test_rank_selects_nearby_then_pin_over_long_walk_without_mesh_search(mesh):
    guide = routes.MarkerRoutes(mesh, [PIN])
    far = dict(TARGET, uid="far", xyz_cm=[18000, 0, 0])
    near = dict(TARGET, uid="near", xyz_cm=[90, 0, 0])
    assert guide.rank(ORIGIN, [far, TARGET, near]) == [near, TARGET, far]
    assert guide.rank(GOAL, [near, TARGET, far]) == [TARGET, far, near]
    assert mesh.plans == mesh.previews == []


def test_pin_is_only_a_hint_and_post_landing_route_uses_measured_feet(mesh):
    guide = routes.MarkerRoutes(mesh, [PIN])
    result = guide.plan(ORIGIN, TARGET)
    assert result["status"] == "ok"
    pin = result["pin"]
    assert pin["id"] == PIN["id"] and "临河区" in pin["name"] and str(pin["id"]) in pin["name"]
    assert pin["marker_cm"] == list(PIN["marker_cm"])
    assert result["path"] == [[[49000, 0, 0], GOAL]]
    assert not routes.landed(ORIGIN, pin)
    assert not routes.landed([49000, 0, 180], pin)
    actual = [49050, 20, 2]
    assert routes.landed(actual, pin)
    after = guide.plan(actual, TARGET, allow_pin=False)
    assert after["pin"] is None and after["path"] == [[actual, GOAL]]
    assert mesh.plans == [pin["feet_cm"], actual]


@pytest.mark.parametrize("changes", [{"unlocked": None}, {"unlocked": False}, {"spawn_cm": None},
                                     {"spawn_cm": (49000, 0, 500)}])
def test_unusable_pins_never_offered(mesh, changes):
    guide = routes.MarkerRoutes(mesh, [{**PIN, **changes}])
    result = guide.plan(ORIGIN, TARGET)
    assert not guide.pins and result["pin"] is None and result["path"] == [[ORIGIN, GOAL]]


def test_rejects_pin_without_a_walk_then_unreachable_has_no_fake_straight_line(mesh):
    guide = routes.MarkerRoutes(mesh, [PIN])
    mesh.blocked.add(49000)
    assert guide.plan(ORIGIN, TARGET)["pin"] is None
    mesh.blocked.add(0)
    blocked = guide.plan(ORIGIN, TARGET)
    assert blocked["status"] == "unreachable" and "path" not in blocked
    assert guide.plan(ORIGIN, dict(TARGET, xyz_cm=[50500, 0, 700]))["reason"] == "no_surface"
    assert guide.plan(ORIGIN, dict(TARGET, world_id=105))["status"] == "unreachable"


def test_partial_guide_only_draws_a_checked_walk_to_the_vicinity(mesh):
    guide = routes.MarkerRoutes(mesh)
    high = dict(TARGET, xyz_cm=[50500, 0, 900])
    result = guide.plan(ORIGIN, high, allow_nearby=True)
    assert result["partial"] and not result["remote"]
    assert result["path"][-1][-1] == result["goal_cm"] == GOAL
    assert result["goal_cm"] != high["xyz_cm"]
    mesh.blocked.add(0)
    assert guide.plan(ORIGIN, high, allow_nearby=True)["status"] == "unreachable"


def test_manual_device_has_two_separate_walks(mesh, monkeypatch):
    guide = routes.MarkerRoutes(mesh)
    trigger, end = [500, 0, 0], [1000, 0, 1500]
    trip = material_routes.Trip(material_routes.Approach(tuple(GOAL), 1, False), None, ("SMHook|2",), 20)
    monkeypatch.setattr(routes, "choose", lambda *args: (trip, None))

    def plan(start, goal, **options):
        assert options["via_devices"] == ["SMHook|2"]
        return dict(status="ok", estimated_seconds=20, segments=[
            dict(kind="walk", corners_cm=[ORIGIN, trigger]),
            dict(kind="SMHook", trigger={"feet_cm": trigger}, end={"feet_cm": end}, evidence="pc_observed"),
            dict(kind="walk", corners_cm=[end, GOAL]),
        ])

    monkeypatch.setattr(mesh, "plan", plan)
    result = guide.plan(ORIGIN, TARGET)
    assert result["path"] == [[ORIGIN, trigger], [end, GOAL]]
    assert result["devices"] == [dict(kind="SMHook", name="钩索", from_cm=trigger, to_cm=end, estimated=False)]


def test_off_route_checks_line_interiors_heights_and_disjoint_legs():
    path = [[ORIGIN, ORIGIN, [5000, 0, 0]], [[5000, 0, 2200]]]
    assert not routes.off_route([2400, 500, 0], path)
    assert not routes.off_route([5000, 0, 2300], path)
    assert routes.off_route([5000, 0, 1100], path)
    assert routes.off_route([6000, 0, 0], path)
    assert routes.off_route([2000, 0, 550], path)
    assert routes.off_route(ORIGIN, [])


def test_completed_walks_and_devices_drop_out_after_landing():
    path = [[ORIGIN, [5000, 0, 0]], [[5000, 0, 2200], [10000, 0, 2200]]]
    index, remaining = routes.remaining_walk([6200, 80, 2200], path)
    assert index == 1 and remaining == [[[6200, 0, 2200], [10000, 0, 2200]]]
    assert path[1][0] == [5000, 0, 2200]


def test_cancellation_precedes_any_planning(mesh):
    guide = routes.MarkerRoutes(mesh)

    def stop():
        raise InterruptedError

    with pytest.raises(InterruptedError):
        guide.plan(ORIGIN, TARGET, check=stop)
    assert not mesh.previews and not mesh.plans
