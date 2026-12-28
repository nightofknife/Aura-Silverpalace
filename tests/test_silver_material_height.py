"""Ground pickup first. A grab requires a strictly elevated, visible anchor."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from plans.silver_city.src.services import material_collection as mc
from plans.silver_city.src.services import material_routes as routes
from plans.silver_city.src.services import material_grab as grab

CORE = mc.Point(123, 41030003, (400, 0, 32500), 11, 12, 12)
START = (0, 0, 32000)
UPPER = (400, 0, 32400)


def runner():
    nav = routes.MaterialNavigator.__new__(routes.MaterialNavigator)
    nav.height = 192.
    nav.guard = SimpleNamespace(check=lambda: None, check_manual_keys=lambda: None,
                                service={"generation": 7})
    nav.access = SimpleNamespace(modes=lambda a, b: (), devices=())
    nav.pins, nav.previous, nav.contact_attempted = {}, {}, set()
    return nav


def test_pawn_height_measured_from_same_stationary_sample(monkeypatch):
    nav = runner()
    readings = [{"pose": {"feet_xyz_cm": START, "character_xyz_cm": (0, 0, 32084.)},
                 "sample": {"generation": 7}, "world": {"in_combat": False}}]*3
    sampler = SimpleNamespace(stream=lambda **kw: iter(readings))
    nav.session = SimpleNamespace(ground_samples=lambda: nullcontext((sampler, 7)))
    monkeypatch.setattr(routes, "controlled", lambda state: True)
    assert nav.stand() == START and nav.height == 168
    readings[-1]["pose"]["character_xyz_cm"] = (0, 0, 32000.)
    with pytest.raises(mc.TargetRuntimeError) as err:
        nav.stand()
    assert err.value.code == "material_height"


def test_raised_walkable_platform_wins_over_grab_from_below(monkeypatch):
    nav = runner()
    assert grab.high_target(CORE, START[2], nav.height)
    checked = []
    nav.nav = SimpleNamespace(
        surfaces=lambda *a, **k: {"status": "ok", "candidates": [{"feet_cm": UPPER, "region": 7}]},
        locate=lambda feet: {"status": "ok", "region": 7},
        preview=lambda a, b, **kw: checked.append(b) or
        {"status": "ok", "preview": True, "estimated_seconds": 3., "links": []})
    monkeypatch.setattr(routes, "positions", lambda *a, **kw: iter(()))
    trip, reason = nav.plan(CORE, START)
    assert not reason and trip.goal.feet == UPPER and not trip.goal.remote
    assert checked == [UPPER] and "scene" not in vars(nav)
    # No matter how close the old street-level aiming position is, a missed
    # walk-up cannot turn into a left click on retry.
    assert nav.plan(CORE, START) == (None, "no_contact_stance")
    assert "scene" not in vars(nav)


@pytest.mark.parametrize("item", [41030001, 41030002, 41030003, 41030004])
def test_no_grab_for_a_low_missed_pickup_or_failed_arrival(item, monkeypatch):
    p = mc.Point(123, item, (400, 0, 32500), 11, 12, 12)
    run = mc.MaterialRun.__new__(mc.MaterialRun)
    run.guard = SimpleNamespace(check_manual_keys=lambda: None)
    run.first = mc.Snapshot(7, (400, 0, 32496), {item: 5}, {p.id: "A"})
    run.scan = lambda: run.first
    run.started, run.targets = True, {item: 1}
    run.navigator = runner()
    run.navigator.stand = lambda: UPPER
    run.navigator.travel = lambda *args: None
    monkeypatch.setattr(mc, "Grab", lambda *a: pytest.fail("Unexpected aim or press"))
    for stance in (routes.Approach(UPPER, 1, False), routes.Approach(START, 1, True)):
        run.navigator.plan = lambda *a: (routes.Trip(stance, None, (), 0.), None)
        assert run.visit(p, run.first.position, 0) == "contact_pending"


def test_contact_query_does_not_require_line_of_sight_or_minimum_horizontal_range(monkeypatch):
    nav = runner()
    nav.nav = SimpleNamespace(
        surfaces=lambda *a, **k: {"status": "ok", "candidates": [
            {"feet_cm": (400, 0, 32260), "region": 7},
            {"feet_cm": UPPER, "region": 7}]},
        locate=lambda f: {"status": "ok", "region": 7})
    monkeypatch.setattr(routes, "positions", lambda *a, **k: iter([]))
    choices, why = nav.candidates(CORE, START)
    assert why is None and choices == [routes.Approach(UPPER, 7, False)]
    assert "scene" not in vars(nav)


def test_approach_alternatives_do_not_swap_between_contact_and_grab():
    walk = routes.Approach(UPPER, 7, False)
    high = routes.Approach(START, 7, True)
    for first in (walk, high):
        trip = routes.with_alternatives(routes.Trip(first, None, (), 1), [walk, high])
        assert trip.alternatives == ()


def test_actual_press_script_rechecks_live_capsule_and_foot_height():
    lua = pytest.importorskip("lupa.lua54")
    vm = lua.LuaRuntime()
    vm.execute("""
    pressed=0
    function test(hh,feetZ)
        local cfg={PosZ=32500,TemplateID=11,BlockID=12}
        local id=123
        local v={X=0,Y=0,Z=feetZ+hh}
        local w={CollectionObjList={[123]={ServerID=123,TemplateID=11,BlockID=12,
                   IsCreated=true,IsDeActive=false,IsServerUnlocked=true,CollectStatus=1}}}
        local inp={SimulateLogicKeyInput=function() pressed=pressed+1 end}
        local sys={IsAbsorbingState=false}
        local pc={IsMoveInputIgnored=function()return false end,IsLookInputIgnored=function()return false end}
        local normal,available,n,left=true,true,1,9
        local UE={ESPInputTriggerType={Pressed=1}}
        local ITEM,BASE,X0,Y0,Z0=41030003,1,0,0,v.Z
    """ + grab._PRESS + """
    end
    """)
    test = vm.globals().test
    assert test(96., 32500-230.4) == "contact_required"
    assert test(96., 32495) == "contact_required"
    assert test(102., 32500-240) == "contact_required"
    assert vm.globals().pressed == 0
    test(96., 32500-231)
    assert vm.globals().pressed == 1
    # Parse and compile the complete generated command, without any game access.
    stub = grab.Frame("normal", False, 1, 1, 1, (0, 0, 32096), (0, 0, 32130), 0, 0, 192.)
    for before in (None, stub):
        source = grab._line(CORE, 77, before).decode().split(" ", 2)[-1]
        vm.compile(source)
