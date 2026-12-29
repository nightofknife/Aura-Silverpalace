from types import SimpleNamespace

import pytest

from plans.silver_city.src.services import material_collection as m, material_routes as routes


def test_actual_elevated_sand_line_and_other_floor():
    position = (131629.70, 64051.01, 33084.65)
    assert routes.in_reach(position, (132369, 64045, 33992))
    assert not routes.in_reach(position, (131562, 65847, 34421))
    assert not routes.in_reach(position, (131629, 64052, 33992))


def test_graph_filters_do_not_promote_speculative_links_to_routes():
    access = routes.Access.__new__(routes.Access)
    access.components = {1: 1, 2: 1, 3: 2, 4: 3}
    access.edges = {1: [(2, "SMRapidAscent", "up")], 2: [(3, "SMFP", "line")]}
    access.cache = {}
    access.devices = tuple(routes.MODES)
    assert access.modes(1, 2) == ()
    assert "SMFP" not in access.modes(1, 3)
    assert "SMFP" in access.modes(1, 4)
    assert access.modes(4, 1) is None
    assert not access.permits(1, 4, access.devices, ("line",))
    assert access.permits(1, 3, access.devices, ("line",))
    assert access.permits(1, 4, access.devices, ())
    assert access.modes(None, 1) == access.devices
    goal = routes.Approach((300, 0, 350), 4, True)
    nav = SimpleNamespace(locate=lambda pos: {"region": 1}, preview=lambda *a, **kw: {"status": "no_path"})
    assert routes.choose(nav, [goal], (0, 0, 0), {}, access, lambda: None) == (None, "navigation_no_route")


def test_free_pin_and_alternative_stance():
    old = routes.Approach((100, 20, 0), 3, True)
    new = routes.Approach((350, 0, 0), 3, True)
    access = SimpleNamespace(modes=lambda a, b: () if a == b else None)
    nav = SimpleNamespace(locate=lambda p: {"region": p[2]},
                          preview=lambda *a, **k: {"status": "ok", "preview": True, "links": [], "estimated_seconds": 3})
    trip, reason = routes.choose(nav, [old, new], (0, 0, 1), {112: (180, 0, 3)}, access, lambda: None,
                                 avoid=old.feet)
    assert reason is None and trip.pin == 112 and trip.goal == new


def test_broken_corridor_is_not_a_region_wide_rejection():
    goals = [routes.Approach((x, 0, 0), 3, False) for x in (125, 140, 155)]
    tried = []

    def preview(start, goal, **kwargs):
        tried.append(goal)
        if goal != goals[-1].feet:
            return dict(status="coverage_unknown", reason="incomplete_corridor", preview=True)
        return dict(status="ok", preview=True, links=[], estimated_seconds=.5)

    nav = SimpleNamespace(locate=lambda _: {"region": 3}, preview=preview)
    access = SimpleNamespace(modes=lambda *_: (), devices=())
    trip, reason = routes.choose(nav, goals, (0, 0, 0), {}, access, lambda: None)
    assert reason is None and trip.goal == goals[-1]
    assert tried == [g.feet for g in goals]


def test_only_refine_when_elevated_views_are_blocked(monkeypatch):
    calls = []
    point = m.Point(100092, 41030003, (0, 0, 440), 1, 1, 1)
    narrow = routes.Approach((420, 0, 0), 3, True)

    def samples(*args, refine, **kwargs):
        calls.append(refine)
        yield narrow if refine else routes.Approach((520, 0, 0), 3, True)

    monkeypatch.setattr(routes, "positions", samples)
    goals, why = routes.visible_approaches(None, point, (1700, 0, 0), lambda p: int(p == narrow.feet),
                                         lambda: None, height=192.)
    assert goals == [narrow] and not why and calls == [False, True]
    calls.clear()
    low = m.Point(2, 41030003, (0, 0, 180), 1, 1, 1)
    assert not routes.visible_approaches(None, low, (1700, 0, 0), lambda p: 3, lambda: None,
                                       height=192.)[0]
    assert calls == [False]


def test_submit_one_trip_to_final_stance_with_device_order_and_avoidance():
    calls = []
    def navigate(nav, goal, **kw):
        calls.append((goal, kw))
        return dict(ok=True, stationary=True, background=True, system_input=False)
    controller = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    controller.nav = SimpleNamespace(route_style="fastest")
    controller.guard = SimpleNamespace(check_manual_keys=lambda: None)
    controller.session = SimpleNamespace(navigate=navigate)
    controller.hooks = object()
    links = ("SMRapidAscent|special:100001002004:110045:trigger|special:100001002004:110045:target",
             "SMFP|special:100001002004:110046|A_to_B")
    controller.access = SimpleNamespace(observed={links[0]})
    goal = routes.Approach((157721, 47439, 33491), 1, True)
    controller.travel(routes.Trip(goal, None, links, 20.), (159471, 45195, 32110))
    (actual, kwargs), = calls
    assert actual == goal.feet and kwargs["via_devices"] == links
    assert kwargs["local_avoidance"] and kwargs["hook_map"] is controller.hooks
    assert kwargs["devices"] == ("SMRapidAscent", "SMFP") and kwargs["max_transfers"] == 2
    assert kwargs["mode"] == "estimated"


def test_type2_verification_is_per_link():
    tested = "SMHook|special:100001001002:20019|type2"
    estimated = "SMHook|special:100001001001:30194|type2"
    calls = []
    def navigate(nav, goal, **kw):
        calls.append((kw["mode"], kw["via_devices"]))
        return dict(ok=True, stationary=True, background=True, system_input=False)
    controller = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    controller.nav = object()
    controller.guard = SimpleNamespace(check_manual_keys=lambda: None)
    controller.access = SimpleNamespace(observed={tested})
    controller.session = SimpleNamespace(navigate=navigate)
    controller.hooks = object()
    for link in (tested, estimated):
        controller._walk((158790, 46036, 32708), (link,))
    assert calls == [("observed", (tested,)), ("estimated", (estimated,))]


def test_bundled_hook_index_wins_and_cannot_fall_back_to_another_mesh(monkeypatch, tmp_path):
    (tmp_path / "navigation-fixed-hooks-type2.json").touch()
    nav = SimpleNamespace(_data=tmp_path, info=dict(map_id="main", map_version="pc", mesh_revision="7"))
    assert routes._hook_index(nav) is None
    (tmp_path / "hook-map.json").touch()
    index = SimpleNamespace(meta=nav.info.copy())
    monkeypatch.setattr(routes, "HookMap", lambda path: index)
    assert routes._hook_index(nav) is index
    index.meta["mesh_revision"] = "8"
    with pytest.raises(m.TargetRuntimeError, match="版本不一致"):
        routes._hook_index(nav)


@pytest.mark.parametrize("bundle", [None, "isolated-map"])
def test_collection_map_selection_is_explicit_and_local(monkeypatch, bundle):
    from contextlib import nullcontext
    seen = []
    guard = SimpleNamespace(check_manual_keys=lambda: None)
    session = SimpleNamespace(target=SimpleNamespace(operation=nullcontext), release_all=lambda: seen.append("end"))
    monkeypatch.setattr(m.background_movement, "stop_channel", lambda target: nullcontext())
    monkeypatch.setattr(m, "WindowDrive", lambda *args: guard)
    monkeypatch.setattr(m, "FastestPlanner", lambda **kw: nullcontext(kw))
    movement = SimpleNamespace(harvest=nullcontext)
    monkeypatch.setattr(m, "MaterialRun", lambda _s, nav, *_: SimpleNamespace(
        scan=lambda: nav, visit=None, movement=movement))
    monkeypatch.setattr(m, "harvest", lambda ps, targets, scan, visit, **kwargs: scan())
    result = m.collect(session, {41030003: 1}, navigation_data=bundle)
    assert isinstance(result.pop("actor"), m.FixedWalker)
    assert result == ({"data": bundle} if bundle else {})
    assert seen == ["end"]


def test_do_not_change_device_scope_on_exception():
    calls = []
    def fail(nav, goal, **kw):
        calls.append((nav.route_style, kw["via_devices"]))
        raise m.TargetRuntimeError("device_unconfirmed", "missing")
    controller = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    controller.nav = SimpleNamespace(route_style="fastest")
    controller.guard = SimpleNamespace(check_manual_keys=lambda: None)
    controller.session = SimpleNamespace(navigate=fail)
    controller.hooks = None
    controller.access = SimpleNamespace(observed=set())
    with pytest.raises(m.TargetRuntimeError):
        controller._walk((1, 2, 3), ("SMRapidAscent|a|b",))
    assert controller.nav.route_style == "fastest"
    assert calls == [("fastest", ("SMRapidAscent|a|b",))]


def test_mixed_quota_counts_incidental_pickup_and_skips_grab(monkeypatch):
    a, b, c, d = m.NAMES
    points = [m.Point(i, item, (4000*i, 0, 0), 1, 1, 1) for i, item in enumerate([a, b, c, d], 1)]
    first = m.Snapshot(1, (0, 0, 0), dict.fromkeys(m.NAMES, 0), dict.fromkeys(range(1, 5), "A"))
    last = m.Snapshot(1, (4000, 0, 0), {a: 1, b: 0, c: 1, d: 0}, {1: "C", 2: "A", 3: "D", 4: "A"})
    log = []
    runner = m.MaterialRun.__new__(m.MaterialRun)
    runner.started, runner.first, runner.targets = True, first, {a: 1, c: 1}
    runner.guard = SimpleNamespace(check_manual_keys=lambda: None)
    runner.navigator = SimpleNamespace(stand=lambda: first.position,
                                       plan=lambda p, pos: (SimpleNamespace(id=p.id, goal=p.xyz), None),
                                       travel=lambda trip, start: log.append(trip.id))
    monkeypatch.setattr(runner, "scan", lambda: last)
    result = m.harvest(points, runner.targets, lambda: last if log else first, runner.visit)
    assert log == [1] and result["complete"] and result["materials"][m.NAMES[c]]["changed"] == [3]
