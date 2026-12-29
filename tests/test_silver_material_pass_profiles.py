"""Profile stitching must retain wall, floor, rolling-curve and revision checks."""
from math import dist

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_pass as passes
from plans.silver_city.src.services.ground_path import GroundPath
from plans.silver_city.src.services.material_pass_path import ProfiledPass, join_profiled_walks, pass_validator
from plans.silver_city.src.services.material_timing import recording
from test_silver_material_pass import START, data, select


class Hill:
    """The endpoints are flat, but the walk between them rises by 52 cm."""
    route_style = "fastest"

    def __init__(self, *, hill=True, entry=4, fault=None):
        self.info = dict(map_id="SP_OW_Main", map_version="v9", mesh_revision="test", walk_step_cm=35)
        self.hill, self.entry, self.fault = hill, entry, fault
        self.plans, self.traces, self.profiles = [], [], []

    def height(self, x):
        return max(0., min(x,400.-x)*.26) if self.hill else 0.

    def region(self, x):
        return self.entry if x < 150 else 4

    def plan(self, a, b, **kwargs):
        self.plans.append((a,b,kwargs))
        rev = len(self.plans)
        start = dict(requested_cm=a, feet_cm=a, region=self.region(a[0]), surface=100+rev)
        target = dict(requested_cm=b, feet_cm=b, region=self.region(b[0]), surface=101+rev,
                      arrival="settled", require_grounded=True, radius_xy_cm=35., tolerance_z_cm=40.)
        segment = dict(kind="walk", corners_cm=[a,b], corridor=[start["surface"],target["surface"]],
                       end=target, length_cm=dist(a,b))
        route = dict(self.info, status="ok", start=start, target=target, segments=[segment],
                     route_revision=rev, route_style=kwargs["route_style"], motion=dict(predicted_arrival=True))
        if rev>1 and self.fault:
            self.fault(route)
        return route

    def walk_heights(self, route, points, corridor):
        assert route["route_revision"] == len(self.plans)
        self.profiles.append(route["route_revision"])
        x = points[0][0]
        return dict(self.info, status="ok", route_revision=len(self.plans),
                    heights=[[self.height(x+i*25) for i in range(17)]])

    def ground_trace(self, revision, pts):
        assert revision == len(self.plans)
        assert 2 <= len(pts) <= 161
        assert all(dist(a[:2],b[:2])<=80 for a,b in zip(pts,pts[1:]))
        self.traces.append((revision,pts))
        zs = [self.height(p[0]) for p in pts]
        if any(abs(p[2]-h)>40 for p,h in zip(pts,zs)):
            return dict(status="blocked")
        return dict(self.info, status="ok",route_revision=revision, heights_cm=zs,
                    start_region=self.region(pts[0][0]),end_region=self.region(pts[-1][0]))


def prepare(nav, n=3, check=lambda:None, heading=None):
    run,trip,_=data(n)
    return passes._prepare(nav,START,select(run,trip),4,check,heading=heading)


def test_correct_profile_crosses_rise_and_rechecks_all_legs_on_current_revision(tmp_path):
    nav = Hill(entry=3)
    heading = dict(camera_yaw=87., camera_pitch=-9., character_yaw=81., gait="Run")
    with recording(tmp_path) as rec:
        route,path,group = prepare(nav,heading=heading)
        assert any(r["event"]=="pass_direct_rejected" and r["reason"]=="ground" for r in rec.rows)
        assert [r["target_id"] for r in rec.rows if r["event"]=="pass_profile_leg"]==[1,2,3]
    assert isinstance(path,ProfiledPass)
    assert [p.point.id for p in group]==[1,2,3]
    assert path.revision==route["route_revision"]==4
    assert path.heights_cm[0][8]==52. and path.approach_cm==400. and path.entry_region==3
    assert nav.profiles==[2,3,4]
    assert [(pts[0][0],pts[-1][0]) for rev,pts in nav.traces if rev==4][:3]==[(0,400),(400,800),(800,1200)]
    for i,(_,_,opts) in enumerate(nav.plans[1:]):
        assert opts==dict(grounded=True,capabilities=[],rolling_walk=True,max_transfers=0,
                         route_style="fastest",**({} if i else heading))
    validate=pass_validator(nav,path,4)
    assert validate(4,START,[[25,0,6.5,50,0,13]])["status"]=="ok"
    nav.region=lambda x:3
    assert validate(4,(500,0,0),[[525,0,0,550,0,0]])["status"]=="blocked"
    assert validate(4,(390,0,2.6),[[415,0,0,440,0,0]])["status"]=="blocked"


def test_easy_route_keeps_cheap_single_plan():
    nav=Hill(hill=False)
    route,path,group=prepare(nav)
    assert len(nav.plans)==1 and not nav.profiles and len(group)==3
    assert type(path) is GroundPath and path.revision==route["route_revision"]==1


def test_rejects_unverified_smoothed_start_before_sending_movement(tmp_path):
    nav=Hill(hill=False)
    original=nav.ground_trace
    def wall(rev,pts):
        # First and second sample coincide on the rolling spline. Straight
        # ground sweeps pass, but the controller's actual curve would not.
        if dist(pts[0],pts[1])<.01:
            return dict(status="blocked")
        return original(rev,pts)
    nav.ground_trace=wall
    with recording(tmp_path) as rec:
        assert prepare(nav,2) is None
        reasons=[(r["event"],r.get("reason")) for r in rec.rows if "rejected" in r["event"]]
        assert reasons==[("pass_direct_rejected","curve"),("pass_profile_rejected","curve")]


@pytest.mark.parametrize("fault",["teleport","device","region","unpredicted","target","unreachable"])
def test_fallback_is_still_a_single_confirmed_walk_per_leg(fault):
    def corrupt(route):
        if route["route_revision"]!=3:
            return
        if fault=="teleport":
            route["segments"][0]["kind"]="teleport"
        if fault=="device":
            route["segments"].append(dict(kind="SMRapidAscent"))
        if fault=="region":
            route["start"]["region"]=5
        if fault=="unpredicted":
            route["motion"]["predicted_arrival"]=False
        if fault=="target":
            route["target"]["requested_cm"]=(1000.,0.,0.)
        if fault=="unreachable":
            route["status"]="unreachable"
    nav=Hill(fault=corrupt)
    assert not prepare(nav)
    assert nav.profiles==[2] and len(nav.plans)==3


def test_stale_mesh_and_manual_takeover_never_downgrade_to_walking():
    nav=Hill(fault=lambda r:r.update(mesh_revision="new"))
    with pytest.raises(TargetRuntimeError) as error:
        prepare(nav)
    assert error.value.code=="navigation_state_lost"
    nav=Hill()
    def cancel():
        if len(nav.plans)>=2:
            raise TargetRuntimeError("movement_interrupted","manual")
    with pytest.raises(TargetRuntimeError,match="manual"):
        prepare(nav,check=cancel)
    assert len(nav.plans)==2 and not nav.profiles


def test_reusing_a_stale_route_or_stale_height_reply_aborts_before_control():
    nav=Hill(fault=lambda r:r.update(route_revision=2))
    with pytest.raises(TargetRuntimeError) as err:
        prepare(nav)
    assert err.value.code=="navigation_state_lost"
    nav=Hill()
    nav.walk_heights=lambda *args:dict(status="discard_stale")
    with pytest.raises(TargetRuntimeError) as err:
        prepare(nav)
    assert err.value.code=="navigation_state_lost"


def test_first_blocked_chord_is_not_rechecked_for_every_shorter_group():
    nav=Hill()
    assert prepare(nav,4)
    assert len([rev for rev,_ in nav.traces if rev==1])==1


@pytest.mark.parametrize("fault",["wall","floor","disconnect","wrong_start","seam","stale"])
def test_final_revision_rejects_a_blocked_stale_or_disconnected_joint(fault):
    nav=Hill()
    original=nav.ground_trace
    def check(rev,pts):
        hit=original(rev,pts)
        if rev==4 and pts[0][0]==400:
            if fault=="wall":return dict(status="blocked")
            if fault=="floor": hit["heights_cm"][3]+=3
            if fault=="disconnect":hit["end_region"]=9
            if fault=="wrong_start":hit["start_region"]=8
            if fault=="seam":hit["heights_cm"][0]+=1
            if fault=="stale":hit["route_revision"]=3
        return hit
    nav.ground_trace=check
    if fault=="stale":
        with pytest.raises(TargetRuntimeError) as error:
            prepare(nav)
        assert error.value.code=="navigation_state_lost"
    else:
        assert not prepare(nav)


def test_long_walk_rechecks_both_sides_of_the_160_edge_boundary():
    nav=Hill(hill=False)
    nav.plans.extend([None,None])
    def walk(a,b,rev):
        return GroundPath([(a,0,0),(b,0,0)],revision=rev,includes_start=True,
                          allow_grade=True,heights_cm=((0.,)*((b-a)//25+1),),walk_step_cm=35)
    legs=[walk(0,4250,1),walk(4250,4650,2)]
    assert join_profiled_walks(nav,legs,4,4,lambda:None)
    assert [(pts[0][0],pts[-1][0]) for _,pts in nav.traces]==[(0,4000),(4000,4250),(4250,4650)]
    assert not join_profiled_walks(nav,[legs[0],walk(4251,4651,2)],4,4,lambda:None)
