"""Pre-route sight selection, with simulated inputs and no live game access."""
from dataclasses import replace
import json
from types import SimpleNamespace

import numpy as np
import pytest

from plans.silver_city.src.services import material_collection as m, material_routes as routes
from plans.silver_city.src.services import material_grab as grab, material_sight as sight


POINT = m.Point(31, 41030003, (0, 0, 136), 1, 2, 3)
START = (500, 0, 0)


def wall(x, y0=-70, y1=70):
    a, b, c, d = [(x, y, z) for y in (y0, y1) for z in (0, 240)]
    return [[a, b, c], [c, b, d]]


def test_two_sided_finite_sight_segments():
    for faces in (wall(250), [face[::-1] for face in wall(250)]):
        view = sight.Sight(POINT, faces)
        assert not view.grade(START)
        assert view.grade((-500, 0, 0)) and view.grade((0, 500, 0))
        assert view.grade((190, 0, 0))
        assert not view.grade((1400, 0, 0))
    assert not sight.Sight(POINT, []).grade(START)


def test_shoulder_offset_blocks_a_clear_centre_line():
    # Facing -X places the right shoulder in -Y.
    view = sight.Sight(POINT, wall(250, -36, -18))
    assert view._view((500, 0, 136))
    assert not view.grade(START)
    assert sight.Sight(POINT, wall(250, 10, 20)).grade(START) == 1


def test_only_the_actual_embedding_solid_can_have_terminal_tolerance():
    sand = replace(POINT, item=41030002)
    embedded = np.array([125., 125.])
    assert sight.Sight(sand, wall(90), embedded).grade(START)
    assert not sight.Sight(sand, wall(90)).grade(START)
    assert not sight.Sight(sand, wall(140), embedded).grade(START)
    assert not sight.Sight(sand, wall(90)+wall(95), np.r_[embedded, 0., 0.]).grade(START)
    assert not sight.Sight(POINT, wall(10)).grade(START)


def test_collision_index_converts_units_checks_last_block_and_does_not_miss_a_long_face():
    # The last face's vertices are all outside the 15 m target neighbourhood.
    triangles = np.array([*([wall(3800)[0]]*128),
                          [(200, -4000, -4000), (200, 4000, -4000), (200, 0, 4000)]])
    vertices = triangles.reshape(-1, 3)[:, [0, 2, 1]] * [.01, .01, -.01]
    faces = np.arange(len(vertices)).reshape(-1, 3)
    calls = []
    scene = sight.Scene(vertices, faces, np.empty((0, 2), int), lambda: calls.append(1))
    target = scene.target(POINT)
    assert target is scene.target(POINT)
    assert not target.grade(START)
    assert target.grade((-500, 0, 0))
    assert calls


def test_sight_and_grab_use_the_same_aim_but_atlas_identity_remains_the_root():
    plant = replace(POINT, item=41030001)
    assert tuple(sight.Sight(plant, wall(350)).aim) == grab.aim_point(plant) == (0, 0, 156)
    assert b"cfg.PosZ~=(136)" in grab._line(plant, 8)
    assert grab.aim_point(POINT) == POINT.xyz


def test_occluded_nearest_in_same_region_does_not_hide_side_approach(monkeypatch):
    near = routes.Approach((450, 0, -150), 7, True)
    side = routes.Approach((0, 350, -150), 7, True)
    monkeypatch.setattr(routes, "contact_approaches", lambda *a, **k: ([], "no_contact_stance"))
    monkeypatch.setattr(routes, "positions", lambda *a, **k: iter((near, side)))
    preview = []
    nav = SimpleNamespace(locate=lambda _: {"region": 7},
                          preview=lambda a, b, **kw: preview.append(b) or
                          {"status": "ok", "links": [], "estimated_seconds": 3, "preview": True})
    guard = SimpleNamespace(check=lambda: None, check_manual_keys=lambda: None)
    runner = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    runner.guard, runner.nav = guard, nav
    runner.height, runner.contact_attempted = 192., set()
    runner.scene = SimpleNamespace(target=lambda p: sight.Sight(p, wall(250)))
    runner.access = SimpleNamespace(modes=lambda a, b: ())
    runner.pins, runner.previous = {}, {}
    trip, why = runner.plan(POINT, START)
    assert trip.goal == side and why is None
    assert preview == [side.feet]
    assert runner.plan(POINT, START) == (None, "no_visible_stance")
    assert preview == [side.feet]


def test_multi_floor_requires_unique_surface_at_actual_feet():
    hits = [dict(feet_cm=(20, 50, z), surface=i) for i, z in enumerate((700, 0, -300))]
    nav = SimpleNamespace(locate=lambda p: {700: {"status": "ok", "surface": 0},
        0: {"status": "surface_ambiguous"}, -300: {"status": "ok", "surface": 9}}[p[2]])
    assert list(routes._layers(nav, hits, False)) == []
    assert list(routes._layers(nav, hits, True)) == [hits[0]]


def test_no_visible_stance_never_moves_turns_or_presses():
    run = m.MaterialRun.__new__(m.MaterialRun)
    run.started = False
    run.guard = SimpleNamespace(check_manual_keys=lambda: None)
    run.navigator = SimpleNamespace(stand=lambda: START, visible=lambda *a, **kw: False,
                                    plan=lambda *a: (None, "no_visible_stance"))
    assert run.visit(POINT, (500, 0, 96), 0) == "no_visible_stance"
    assert not run.started
    first = m.Snapshot(7, (500, 0, 96), {POINT.item: 9}, {POINT.id: "A"})
    visits = []
    report = m.harvest([POINT], {POINT.item: 1}, lambda: first,
                       lambda *a: visits.append(1) or "no_visible_stance")
    assert visits == [1] and not report["complete"]
    assert report["materials"][m.NAMES[POINT.item]]["remaining"] == {POINT.id: "no_visible_stance"}


def test_arrival_drift_cannot_turn_a_clear_plan_into_a_blind_grab():
    run = m.MaterialRun.__new__(m.MaterialRun)
    run.guard = SimpleNamespace(check_manual_keys=lambda: None)
    run.first = m.Snapshot(7, (500, 0, 96), {POINT.item: 9}, {POINT.id: "A"})
    run.targets = {POINT.item: 1}
    run.started, run.scan = True, lambda: run.first
    calls = []
    trip = routes.Trip(routes.Approach((0, 350, 0), 1, True), None, (), 3)
    run.navigator = SimpleNamespace(stand=lambda: START, visible=lambda *a, **kw: False, height=192.,
                                     plan=lambda *a: (trip, None), previous={},
                                     travel=lambda trip, start: calls.append(trip))
    assert run.visit(replace(POINT, xyz=(0, 0, 320)), run.first.position, 0) == "arrival_occluded"
    assert calls == [trip] and run.navigator.previous[POINT.id] == START


def test_unmatched_collision_map_cannot_be_used(tmp_path):
    nav = SimpleNamespace(_data=tmp_path, info={"map_id": "wrong", "map_version": "demo", "mesh_revision": "1"})
    with pytest.raises(m.TargetRuntimeError) as err:
        sight.Scene.open(nav, lambda: None)
    assert err.value.code == "material_collision"


@pytest.mark.parametrize("started", [False, True])
def test_only_pre_motion_prediction_rejections_can_try_the_next_visible_goal(started):
    runner = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    runner.guard = SimpleNamespace(check_manual_keys=lambda: None)
    goals = [routes.Approach((x, 0, 0), region, True) for x, region in
             [(100, 1), (130, 1), (230, 2), (300, 1)]]
    trip = routes.with_alternatives(routes.Trip(goals[0], None, (), 1.), goals)
    assert trip.alternatives == (goals[-1].feet,)
    device = replace(trip, alternatives=(), links=("SMHook|a|b",))
    assert routes.with_alternatives(device, goals) == device
    calls = []

    def walk(goal, *, on_event):
        calls.append(goal)
        if len(calls) == 1:
            if started:
                on_event({"stage": "plan", "route": {"status": "ok", "reason": None}})
            on_event({"stage": "plan", "route": {"status": "coverage_unknown",
                                                  "reason": "no_feasible_prediction"}})
            raise m.TargetRuntimeError("navigation_no_route", "rejected")

    runner._walk = walk
    if started:
        with pytest.raises(m.TargetRuntimeError, match="rejected"):
            runner.travel(trip, START)
        assert calls == [goals[0].feet]
    else:
        runner.travel(trip, START)
        assert calls == [goals[0].feet, goals[-1].feet]


def test_pc_planter_flower_shop_and_successful_roof_sight_lines():
    from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION as root
    nav = SimpleNamespace(_data=root, info=json.loads((root / "navigation-index.json").read_bytes()))
    scene = sight.Scene.open(nav, lambda: None)
    points = {p.id: p for p in m.catalog()}
    planter = (101290.5, 32100.7, 33462.3)
    steps = (131692.1, 84801.6, 32346.1)
    assert not scene.target(points[1110002]).grade(planter)
    assert scene.target(points[1110003]).grade(planter)
    assert scene.target(points[1110002]).grade((101300, 31758, 33464))
    assert not scene.target(points[1205008]).grade(steps)
    assert not scene.target(points[1205010]).grade(steps)
    assert not scene.target(points[1205011]).grade(steps)
    assert scene.target(points[1205011]).grade((131709, 84985, 32430))
    assert scene.target(points[1205010]).grade((131315, 85264, 32434))
    assert not scene.target(points[1205016]).grade((133395.5, 85706.2, 32106.1))
    assert scene.target(points[1205016]).grade((132678, 85656, 32434))
    assert scene.target(points[1411001]).grade((54259.44, 94281.55, 35932.71))
    assert scene.target(points[1404009]).grade((131629.7, 64051.01, 32988.65))
