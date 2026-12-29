"""Offline timing-sensitive material routing invariants, without game input."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import material_collection as items, material_routes as routes


SAND = items.Point(1404003, routes.SAND, (0, 0, 400), 1, 2, 3)
START = (500, 0, 0)


@pytest.mark.parametrize("grade", [1, 2, 3])
def test_valid_current_stance_skips_the_entire_fan(monkeypatch, grade):
    monkeypatch.setattr(routes, "positions", Mock(side_effect=AssertionError("unexpected fan")))
    nav = SimpleNamespace(locate=lambda feet: dict(status="ok", region=1))
    choices, why = routes.visible_approaches(nav, SAND, START, lambda pos: grade, lambda: None, height=192)
    assert why is None and choices == [routes.Approach(START, 1, True)]


@pytest.mark.parametrize("grade,high", [(0, True), (3, False)])
def test_direct_route_requires_visible_elevated_sand(monkeypatch, grade, high):
    point = SAND if high else replace(SAND, xyz=(0, 0, 175))
    monkeypatch.setattr(routes, "positions", lambda *a, **kw: iter(()))
    choices, why = routes.visible_approaches(None, point, START, lambda pos: grade, lambda: None, height=192)
    assert not choices and why == "no_surface"


def navigator(monkeypatch):
    nav = SimpleNamespace(locate=lambda pos: dict(status="ok", region=1))
    guard = SimpleNamespace(check_manual_keys=Mock(), check=Mock())
    monkeypatch.setattr(routes, "_hook_index", lambda nav: None)
    monkeypatch.setattr(routes, "Access", lambda *args: SimpleNamespace(observed=set(), modes=lambda *_: ()))
    planner = routes.MaterialNavigator(None, nav, guard)
    planner.pins, planner.height = {}, 192.
    return planner


def test_unsafe_coarse_stance_defers_instead_of_exhausting_the_point(monkeypatch):
    planner = navigator(monkeypatch)
    calls = []
    narrow = routes.Approach((0, 470, 0), 1, True)
    def fan(*args, refine=False, **kw):
        calls.append(refine)
        yield narrow if refine else routes.Approach((0, 600, 0), 1, True)
    monkeypatch.setattr(routes, "contact_approaches", lambda *args, **kw: ([], "no_contact_stance"))
    monkeypatch.setattr(routes, "positions", fan)
    planner.scene = SimpleNamespace(target=lambda p: SimpleNamespace(grade=lambda pos, h: 3 if pos == narrow.feet else 0))
    planner.nav.preview = Mock(return_value=dict(status="ok", preview=True, links=[], estimated_seconds=1))
    assert planner.plan(SAND, START) == (None, "prediction_deferred")
    planner.nav.preview.assert_not_called()
    assert calls == [False]
    trip, reason = planner.plan(SAND, START)
    assert not reason and trip.goal == narrow and trip.pin is None
    assert calls == [False, False, True]


def test_rejects_only_two_first_pass_predictions_then_reuses_rejections(monkeypatch):
    planner = navigator(monkeypatch)
    positions = [routes.Approach((i*150, 0, 0), 3, True) for i in range(1, 5)]
    planner.candidates = Mock(return_value=(positions, None))
    planner.pins = {51: (0, 0, 0)}
    planner.nav.plan = Mock(return_value=dict(status="coverage_unknown", reason="no_feasible_prediction"))
    def choose(nav, goals, start, pins, *a, **k):
        if not pins:
            return None, "navigation_no_route"
        return routes.Trip(goals[0], 51, (), 20.), None
    monkeypatch.setattr(routes, "choose", choose)
    assert planner.plan(SAND, START) == (None, "prediction_deferred")
    assert planner.nav.plan.call_count == 2 and not planner.previous and not planner.contact_attempted
    assert planner.plan(SAND, START) == (None, "navigation_no_route")
    assert [c.args[1] for c in planner.nav.plan.call_args_list] == [goal.feet for goal in positions]


def test_bounds_never_authorize_travel_or_hide_a_shortcut():
    hook = "SMHook|a|b"
    goal = routes.Approach((1000, 500, 0), 2, True)
    pins = {12: (28000, 0, 0), 13: (40000, 0, 0), 14: (60000, 0, 0)}
    access = SimpleNamespace(modes=lambda a, b: ("SMHook",), devices=("SMHook",))
    checked = []
    def preview(start, target, **kwargs):
        checked.append(start)
        return dict(status="ok", preview=True, links=[hook], estimated_seconds=23 if start == START else 1)
    nav = SimpleNamespace(locate=lambda pos: dict(status="ok", region=1), preview=preview,
                          arrival_bounds=lambda *a, **k: dict(status="ok", seconds=[1, 1, 31, 34]))
    trip, why = routes.choose(nav, [goal], START, pins, access, lambda: None)
    assert not why and trip.pin == 12 and checked == [START, pins[12]]
    checked.clear()
    nav.arrival_bounds = lambda *a, **k: dict(status="invalid_request")
    trip, why = routes.choose(nav, [goal], START, pins, access, lambda: None)
    assert not why and trip.pin == 12 and checked == [START, *pins.values()]
