"""Quota, receipts, one drive, and safe fallback for ground pickup batches."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_collection as mc, material_pass as passes
from plans.silver_city.src.services.material_routes import Approach, Trip
from plans.silver_city.src.services.material_sand_sites import SandStand, SandSite
from plans.silver_city.src.services.material_timing import recording
from test_silver_material_pass_path import Map

HERB, CORE = 41030001, 41030003
START=(0.,0.,0.)


def point(i,item=HERB):
    return mc.Point(i,item,(i*400.,0.,96.),1,2,3)


def data(n=4, quota=0):
    points=[point(i+1) for i in range(n)]
    stocks={HERB:10,CORE:10}
    first=mc.Snapshot(17,(0,0,96),stocks,{p.id:"A" for p in points})
    sites={p.id:SandSite(p.xyz,p.xyz,(SandStand((*p.xyz[:2],0.),4,False,25,20),),p.item) for p in points}
    navigator=NS(previous={},height=192.,site_for=lambda p:sites.get(p.id))
    run=NS(points=points,targets={HERB:quota},pass_attempted=set(),first=first,latest=first,
           retrying_stance=False,navigator=navigator)
    return run, Trip(Approach((400.,0.,0.),4,False,sites[1]),None,(),1.), sites


def select(run,trip):
    return passes.select_pass(run,run.points[0],START,trip)


@pytest.mark.parametrize("n,quota,seen,expected",[(4,1,0,0),(4,4,2,2),(4,0,0,4),(10,0,0,6),(2,3,0,2)])
def test_honor_remaining_quota_and_no_single_extra_pass(n,quota,seen,expected):
    run,trip,_=data(n,quota)
    run.latest=replace(run.first,bag={HERB:10+seen})
    assert len(select(run,trip))==expected


def test_only_selected_contacts_same_level_active_and_not_attempted():
    run,trip,sites=data(8)
    run.latest.states[2]="C"
    run.points[2]=point(3,CORE)
    sites[3]=replace(sites[3],item=CORE)
    run.points[7]=replace(run.points[7],xyz=(2850.,0.,96.))
    sites[8]=replace(sites[8],xyz=run.points[7].xyz,stands=(SandStand((2850.,0.,0.),4,False,25,20),))
    for i,change in [(4,dict(region=5)),(5,dict(remote=True)),(6,dict(feet=(2400.,0.,80.)))]:
        sites[i]=replace(sites[i],stands=(replace(sites[i].stands[0],**change),))
    run.pass_attempted.add(7)
    assert [p.point.id for p in select(run,trip)]==[1,8]
    run.targets[CORE]=1
    assert [p.point.id for p in select(run,trip)]==[1,3,8]
    run.navigator.previous[3]=START
    assert [p.point.id for p in select(run,trip)]==[1,8]


def test_does_not_join_remote_device_teleport_or_retry():
    run,trip,_=data()
    assert not select(run,replace(trip,goal=replace(trip.goal,remote=True)))
    assert not select(run,replace(trip,pin=12))
    assert not select(run,replace(trip,links=("SMRapidAscent|1",)))
    run.retrying_stance=True
    assert not select(run,trip)


def map_for_pass():
    nav=Map()
    nav.plan=Mock(return_value=dict(status="ok",route_revision=9,segments=[
        dict(kind="walk",corners_cm=[START,(400.,0.,0.)])]))
    return nav


@pytest.mark.parametrize("offset,expected",[(2.18904,True),(6.,True),(6.01,False)])
def test_live_feet_may_differ_from_projected_start_by_six_cm(tmp_path,offset,expected):
    run,trip,_=data()
    nav=map_for_pass()
    origin=(0.,0.,-offset)
    with recording(tmp_path) as rec:
        result=passes._prepare(nav,origin,select(run,trip),4,lambda:None)
        event=next(row for row in rec.rows if row["event"]=="pass_projection")
        assert event["offset_cm"]==offset and event["tolerance_cm"]==6.
        assert event["accepted"] is expected
    assert bool(result) is expected
    assert nav.ground_trace.called is expected


def test_projection_tolerance_does_not_relax_endpoint_or_floor_check():
    run,trip,_=data()
    nav=map_for_pass()
    group=select(run,trip)
    origin=(0.,0.,-5.)
    assert not passes._prepare(nav,origin,group,5,lambda:None)
    assert nav.ground_trace.called
    nav.plan.return_value["segments"][0]["corners_cm"][-1]=(402.,0.,0.)
    assert not passes._prepare(nav,origin,group,4,lambda:None)


def test_obstructed_chord_can_only_leave_a_checked_prefix():
    run,trip,_=data()
    nav=map_for_pass()
    def blocked(rev,pts):
        if pts[-1][0]>800:
            return dict(status="blocked")
        return nav.sweep(rev,pts)
    nav.ground_trace.side_effect=blocked
    route,path,group=passes._prepare(nav,START,select(run,trip),4,lambda:None)
    assert [p.point.id for p in group]==[1,2] and path.points_cm[-1]==(800.,0.,0.)
    nav.ground_trace.side_effect=lambda *a:dict(status="blocked")
    assert not passes._prepare(nav,START,select(run,trip),4,lambda:None)


@pytest.fixture
def walker(monkeypatch):
    run,trip,_=data()
    host=NS(pid=22,game_pid=30,epoch=15,request=Mock(return_value=dict(
        control_owned=False,control_active=False,control_faulted=False,held_actions=[])))
    owner=NS(host=host,check=Mock(),check_manual_keys=Mock())
    movement=NS(guard=NS(pid=30,stop=Mock(),check_manual_keys=Mock()),pid=22,
                session=NS(target=None),_scene=Mock())
    monkeypatch.setattr(passes,"public_drive",lambda *a:nullcontext(owner))
    monkeypatch.setattr(passes,"require_combat_actions",Mock())
    ctrl=Mock()
    ctrl.nav=map_for_pass()
    ctrl.host=host
    ctrl.stand.return_value=dict(pose={"feet_xyz_cm":START},world={"in_combat":False})
    ctrl.walks=[dict(released=True,stationary=True,background=True,system_input=False)]
    def drive(path, *, local_validator, on_motion):
        assert path.points_cm==tuple((400.*i,0.,0.) for i in range(5))
        for p in path.points_cm:
            on_motion(dict(pose=dict(feet_xyz_cm=p,character_xyz_cm=(*p[:2],96)),support=dict(grounded=True)))
    ctrl.walk.side_effect=drive
    monkeypatch.setattr(passes,"DeviceTravel",Mock(return_value=ctrl))
    return ctrl,lambda:passes.walk_pass(movement,map_for_pass(),select(run,trip),4,None)


def test_single_walk_only_at_final_stop(walker,tmp_path):
    ctrl,walk=walker
    with recording(tmp_path) as rec:
        group=walk()
        assert [r["target_id"] for r in rec.rows if r["event"]=="pass_near"]==[1,2,3,4]
        assert not any(r["event"]=="pass_verified" for r in rec.rows)
    assert len(group)==4
    ctrl.walk.assert_called_once()


@pytest.mark.parametrize("code,released",[("input_result_unknown",True),("movement_interrupted",True),
                                          ("drive_expired",False)])
def test_manual_or_unreleased_failure_never_restarts_chain(walker,code,released):
    ctrl,walk=walker
    ctrl.walk.side_effect=TargetRuntimeError(code,"stop",dict(input_released=released))
    with pytest.raises(TargetRuntimeError,match="stop"):
        walk()
    ctrl.recover_walk.assert_not_called()
    ctrl.walk.assert_called_once()


def _stationary(clock,pos=START):
    return dict(pose=dict(feet_xyz_cm=pos),stationary=True,quality="ready",
                support=dict(grounded=True,falling=False),world=dict(map_id="SP_OW_Main",in_combat=False),
                control=dict(context="world",can_move=True,can_look=True,local_pawn=True,
                             player_controlled=True,paused=False,cursor_visible=False),
                sample=dict(source="live",generation=15,center_source="player",read_ms=11.,game_time_s=clock),
                interaction=dict(evidence=dict(normal=True,busy=False,input_idle=True)))


@pytest.mark.parametrize("fail_twice",[False,True])
def test_camera_only_expiry_may_restart_once_after_verified_idle(walker,tmp_path,fail_twice):
    ctrl,walk=walker
    ctrl.stand.return_value=_stationary(1.)
    ctrl.recover_walk.return_value=_stationary(2.)
    def expired(path,*,local_validator,on_motion):
        on_motion(_stationary(1.1))
        if ctrl.walk.call_count==1 or fail_twice:
            raise TargetRuntimeError("drive_expired","lease",dict(input_released=True,stride_attempted=False))
    ctrl.walk.side_effect=expired
    with recording(tmp_path) as rec:
        assert len(walk())==4
        names=[r["event"] for r in rec.rows]
        assert names.count("pass_start_retry")==1
        assert names.count("pass_interrupted")==int(fail_twice)
        assert names.count("pass_released")==1
    assert ctrl.walk.call_count==2
    assert ctrl.walk.call_args_list[0].args[0] is ctrl.walk.call_args_list[1].args[0]
    ctrl.host.request.assert_called_once()


@pytest.mark.parametrize("reason",["moved","pushed","requested","unknown","busy","manual","generation","stale"])
def test_start_retry_cannot_replay_a_stride_or_ignore_handoff_failure(walker,reason):
    ctrl,walk=walker
    ctrl.stand.return_value=_stationary(1.)
    after=_stationary(2.,(5.,0.,0.) if reason=="pushed" else START)
    ctrl.recover_walk.return_value=after
    detail=dict(input_released=True,stride_attempted=reason=="requested")
    if reason=="unknown":detail.pop("stride_attempted")
    if reason=="generation":after["sample"]["generation"]=16
    if reason=="stale":after["sample"]["game_time_s"]=1.
    if reason=="busy":ctrl.host.request.return_value["held_actions"]=["forward"]
    def expired(path,*,local_validator,on_motion):
        on_motion(_stationary(1.1,(6.,0.,0.) if reason=="moved" else START))
        if reason=="manual":ctrl.check_keys.side_effect=TargetRuntimeError("movement_interrupted","manual")
        raise TargetRuntimeError("drive_expired","lease",detail)
    ctrl.walk.side_effect=expired
    if reason in ("generation","stale","manual","busy"):
        with pytest.raises(TargetRuntimeError) as err:
            walk()
        assert err.value.code=={"manual":"movement_interrupted","busy":"material_stop"}.get(reason,"navigation_state_lost")
    else:
        assert len(walk())==4
    ctrl.walk.assert_called_once()


@pytest.mark.parametrize("forward",[0.,1.])
def test_expired_unacknowledged_stride_is_still_an_attempt(monkeypatch,tmp_path,forward):
    from plans.silver_city.src.services.drive_command import Drive
    from plans.silver_city.src.services.drive_controller import DriveController
    from plans.silver_city.src.services.drive_input import DriveInputs
    from test_silver_drive import Game
    drive=DriveController(Game(),directory=tmp_path)
    def expire(*args,**kwargs):
        raise TargetRuntimeError("drive_expired","no acknowledgement")
    monkeypatch.setattr(DriveInputs,"apply",expire)
    with pytest.raises(TargetRuntimeError) as err:
        drive.run(lambda *_:Drive(look_yaw=.2,forward=forward),duration_ms=1000,record=False)
    assert err.value.code=="drive_expired"
    assert err.value.detail["stride_attempted"] is bool(forward)
    assert err.value.detail["input_released"] is True


def test_missed_contact_is_revisited_and_never_counted_on_passage(monkeypatch):
    run,trip,_=data(3,3)
    first=run.first
    partial=mc.Snapshot(17,(1200,0,96),{HERB:12},{1:"C",2:"A",3:"C"})
    final=mc.Snapshot(17,(800,0,96),{HERB:13},{1:"C",2:"C",3:"C"})
    seen=[]
    def visit(p,*_):
        seen.append(p.id)
        return "pass_pending" if p.id==1 else "contact_pending"
    def scan():
        return [first,partial,final][len(seen)]
    monkeypatch.setattr(mc,"sleep",Mock())
    result=mc.harvest(run.points,run.targets,scan,visit)
    assert result["complete"] and seen==[1,2]
    assert result["materials"][mc.NAMES[HERB]]["gained"]==3


def test_real_catalog_replay_selects_the_same_pair_and_reads_bag_only_at_end(monkeypatch):
    import json
    from plans.silver_city.src.services.material_sand_sites import read_table
    from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION
    info=json.loads((DEFAULT_PC_NAVIGATION/"navigation-index.json").read_bytes())
    sites=read_table(info,other=True)
    selected=[p for p in mc.catalog() if p.id in (1110032,1110033)]
    first=next(p for p in selected if p.id==1110032)
    origin=(101384.63134765625,42095.19348144531,33347.998046875)
    start=mc.Snapshot(99,(*origin[:2],origin[2]+96),{HERB:4},{p.id:"A" for p in selected})
    after=replace(start,bag={HERB:6},states={p.id:"C" for p in selected})
    stand=sites[first.id].stands[0]
    goal=Approach(stand.feet,stand.region,False,sites[first.id])
    nav=NS(nav=Mock(),height=192.,stand=Mock(return_value=origin),previous={},
           plan=Mock(return_value=(Trip(goal,None,(),1.),None)),site_for=lambda p:sites[p.id],
           travel=Mock(side_effect=AssertionError("unexpected single pickup")))
    monkeypatch.setattr(mc,"MaterialNavigator",lambda *a:nav)
    observe=Mock(side_effect=[start,after])
    monkeypatch.setattr(mc,"observe",observe)
    run=mc.MaterialRun(Mock(),nav.nav,NS(pid=1,check_manual_keys=Mock()),selected,{HERB:2},public_host_pid=2)
    def continuous(movement,planner,group,region,listener):
        assert observe.call_count==1
        assert region==6779224
        assert [p.point.id for p in group]==[1110032,1110033]
        assert group[1].feet==sites[1110033].stands[0].feet
        return group
    monkeypatch.setattr(mc,"walk_pass",continuous)
    result=mc.harvest(run.points,run.targets,run.scan,run.visit)
    assert run.pass_attempted=={1110032,1110033}
    assert result["complete"] and observe.call_count==2
    nav.plan.assert_called_once()
    nav.travel.assert_not_called()
