"""Precomputed white-sand areas. All movement, input and bag updates are simulated."""
from dataclasses import replace
import json
from unittest.mock import Mock

import pytest

from plans.silver_city.src.services import material_collection as collection, material_routes as routes
from plans.silver_city.src.services.material_sand_sites import SandSite, SandStand, read_table
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION
from test_silver_material_arrival_modes import POINT, START, VIEW, case, frame, snap
from test_silver_material_route_speed import navigator


def example():
    return SandSite(POINT.xyz, POINT.xyz, (
        SandStand(VIEW, 1, True, 100, 20), SandStand((1550.,0.,0.), 1, True, 35, 20)))


@pytest.fixture
def prepared(monkeypatch):
    runner = navigator(monkeypatch)
    runner.sand_sites = {POINT.id:example()}
    reject = Mock(side_effect=AssertionError("unexpected runtime geometry search"))
    monkeypatch.setattr(routes.Scene, "open", reject)
    monkeypatch.setattr(routes, "positions", reject)
    monkeypatch.setattr(routes, "contact_approaches", reject)
    monkeypatch.setattr(routes, "visible_approaches", reject)
    runner.nav.preview = Mock(return_value=dict(status="ok",preview=True,links=[],estimated_seconds=2.))
    return runner


def test_precomputed_stands_bypass_geometry_and_retry_another_position(prepared):
    trip, why=prepared.plan(POINT,START)
    assert not why and trip.goal.feet==VIEW
    assert trip.goal.site==example()
    other, why=prepared.plan(POINT,START)
    assert not why and other.goal.feet==(1550.,0.,0.)
    assert "scene" not in vars(prepared)


def test_in_area_uses_no_route_previews_or_pin_reads(prepared):
    prepared.pins=None
    pos=(1260.,0.,2.)
    trip, why=prepared.plan(POINT,pos)
    assert not why and trip.goal.feet==pos and trip.seconds==0
    prepared.nav.preview.assert_not_called()
    assert "scene" not in vars(prepared)


def test_contact_does_not_turn_into_remote_pickup(prepared):
    prepared.contact_attempted.add(POINT.id)
    goals,why=prepared.candidates(POINT,VIEW,remote=True)
    assert not goals and why=="no_visible_stance"
    assert not prepared.plan(POINT,VIEW)[0]


def test_wrong_anchor_height_or_material_cannot_reuse_table(prepared):
    assert prepared.site_for(replace(POINT,xyz=(0,0,900))) is None
    assert prepared.site_for(replace(POINT,item=41030003)) is None
    prepared.height=160
    assert prepared.site_for(POINT) is None


def test_covered_site_does_not_trace_sight_before_or_after_movement(case):
    site=example()
    goal=routes.Approach(VIEW,1,True,site)
    case.nav.plan.return_value=(routes.Trip(goal,None,(),3.),None)
    def drive(nav,feet,**options):
        rule=options["arrival"]
        assert rule.matches(frame(VIEW,speed=60.),VIEW)
        assert not rule.matches(frame(VIEW,speed=500.),VIEW)
        assert not rule.matches(frame((VIEW[0],0.,25.),stationary=True),VIEW)
        options["on_event"](dict(stage="walk_end",report=dict(
            stationary=True,released=True,background=True,system_input=False,after={"feet_xyz_cm":VIEW})))
        pytest.fail("point correction attempted inside the baked pickup area")
    case.io.navigate.side_effect=drive
    assert case.run.visit(POINT,START,0)=="bag_increased"
    case.grab.return_value.run.assert_called_once()
    case.nav.visible.assert_not_called()
    case.sight.grade.assert_not_called()
    assert case.run.movement.final_arrival is None


def test_outside_baked_area_does_not_press_or_recheck_sight(case):
    goal=routes.Approach(VIEW,1,True,example())
    case.nav.plan.return_value=(routes.Trip(goal,None,(),3.),None)
    outside=(1400.,0.,0.)
    case.nav.stand.side_effect=[START,outside]
    case.observe.return_value=snap(outside)
    case.io.navigate.return_value=dict(ok=True,stationary=True,background=True,system_input=False)
    assert case.run.visit(POINT,START,0)=="arrival_occluded"
    case.grab.assert_not_called()
    case.nav.visible.assert_not_called()
    case.sight.grade.assert_not_called()


def test_verified_live_locations_still_in_baked_areas():
    info=json.loads((DEFAULT_PC_NAVIGATION/"navigation-index.json").read_bytes())
    table=read_table(info)
    catalog={p.id:p for p in collection.catalog() if p.item==routes.SAND}
    assert table.keys()==catalog.keys()
    assert table[1404003].area((131941.054531,64366.086938,32988.856645))
    assert table[1404009].area((131629.7,64051.,32988.65))
    assert not table[1404003].area((131963.,64272.,32988.))
    for key,site in table.items():
        assert site.xyz==catalog[key].xyz==site.aim
        for s in site.stands:
            assert s.contains(s.feet)
            assert not s.contains((*s.feet[:2],s.feet[2]+s.tolerance_z_cm+1))
            assert routes.high_target(catalog[key],s.feet[2],192.)==s.remote


@pytest.mark.parametrize("problem",["mesh","height","range","aim","radius","type","version","duplicate"])
def test_table_corruption_is_rejected(tmp_path,problem):
    info=dict(map_id="SP_OW_Main",map_version="map",mesh_revision="a"*64)
    stand=dict(feet=VIEW,region=1,remote=True,radius_cm=25,tolerance_z_cm=20)
    entry=dict(xyz=POINT.xyz,aim=POINT.xyz,stands=[stand])
    table=dict(info,version=1,height_cm=192,range_cm=1200,points={str(POINT.id):entry})
    if problem=="mesh":table["mesh_revision"]="b"*64
    if problem=="height":table["height_cm"]=170
    if problem=="range":table["range_cm"]=1201
    if problem=="aim":entry["aim"]=(2001,0,480)
    if problem=="radius":stand["radius_cm"]=1200
    if problem=="type":stand["remote"]=False
    if problem=="version":table["version"]=True
    text=json.dumps(table)
    if problem=="duplicate":text='{"version":1,'+text[1:]
    path=tmp_path/"sites.json"
    path.write_text(text,encoding="utf8")
    with pytest.raises(ValueError):
        read_table(info,path)
