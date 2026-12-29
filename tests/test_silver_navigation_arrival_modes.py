"""End-to-end navigation policy tests using simulated PC frames. Never open a real game."""
from contextlib import nullcontext
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import bridge_adapter_service as bridge, public_navigation, public_walk
from plans.silver_city.src.services.arrival import Arrival
from plans.silver_city.src.services.device_travel import DeviceTravel
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.motion_sampler import MotionSampler
from test_silver_device_travel import FakeSession, SCOPE
from test_silver_navigation_interrupt import START, END, route, scene
from test_silver_public_walk import Host


def make(policy=None, **options):
    game = FakeSession()
    game.live = scene(START)
    nav = Mock(info=SCOPE,route_style=None)
    nav.plan.return_value=route()
    nav.locate.side_effect=lambda p,**kw: dict(**SCOPE,status="ok",route_revision=8,surface=1,feet_cm=list(p))
    journey = DeviceTravel(game,nav,check=Mock(),arrival=policy,**options)
    journey.walk = Mock()
    return journey


def stop_at(trip, *stops):
    positions = iter(stops)
    def finish(path, action=None, **kwargs):
        trip.session.live=scene(next(positions))
        trip.walks.append(dict(path_ok=False, released=True,stationary=True,route_revision=8,
                               after=trip.session.live["pose"]))
    trip.walk.side_effect=finish


@pytest.mark.parametrize("factory",[
    lambda:Arrival.radius(True), lambda:Arrival.radius(0), lambda:Arrival.radius(float("inf")),
    lambda:Arrival.radius(30,tolerance_z_cm=float("nan")), lambda:Arrival.radius(35,center_cm=[1,2]),
    lambda:Arrival.condition(None),lambda:Arrival("unknown"), lambda:Arrival("exact",radius_cm=9),
    lambda:make(Arrival.radius(100),intermediate=True), lambda:make("radius"),
])
def test_invalid_policy_before_movement(factory):
    with pytest.raises(ValueError):
        factory()


@pytest.mark.parametrize("policy", [None,Arrival.exact()])
def test_default_and_exact_require_coordinate(policy):
    journey=make(policy)
    stop_at(journey, END)
    receipt=journey.run(END)
    assert receipt["ok"] and receipt["error_xy_cm"] == 0
    assert journey.walk.call_count==1


@pytest.mark.parametrize("policy", [
    Arrival.radius(200), Arrival.condition(lambda frame:frame["pose"]["feet_xyz_cm"][1] >= 1800),
])
def test_final_stop_honors_rule_before_correction_and_interaction(policy):
    callback=Mock()
    journey=make(policy,on_arrived=callback)
    stop_at(journey,(2000,1800,0))
    receipt=journey.run(END)
    assert receipt["ok"] and receipt["error_xy_cm"]==200
    assert receipt["arrival_reason"]==policy.mode
    assert journey.walk.call_count==1 and not journey.nav.update.called
    callback.assert_called_once_with(receipt)
    assert receipt["target"]["radius_xy_cm"]==35
    assert "arrival" not in journey.nav.plan.call_args.kwargs


def test_start_inside_prevents_map_and_teleport():
    journey=make(Arrival.radius(200),fast_travel=True,on_arrived=Mock())
    journey._departure=Mock(side_effect=AssertionError("should not open the map"))
    journey.session.live=scene((2000,1810,0))
    result=journey.run(END)
    assert result["walks"]==[] and result["arrival_reason"]=="radius"
    journey.on_arrived.assert_called_once_with(result)
    journey.nav.plan.assert_not_called()


def test_alt_center_is_distinct_from_route_target():
    center=[50.,0.,0.]
    journey=make(Arrival.radius(100, center_cm=center))
    center[0]=10000
    assert journey.run(END)["walks"]==[]
    assert journey.arrival.center_cm==(50.,0.,0.)


def test_ordered_device_cannot_be_skipped_by_condition():
    journey=make(Arrival.condition(lambda state:True),fast_travel=True)
    with pytest.raises(TargetRuntimeError) as caught:
        journey.run(END,via_devices=["SMRapidAscent|01"])
    assert caught.value.code=="navigation_scope" and journey.nav.plan.called


def test_non_matching_final_condition_cannot_authorize_callback():
    journey=make(Arrival.condition(lambda state:False),on_arrived=Mock())
    stop_at(journey,END)
    with pytest.raises(TargetRuntimeError) as caught:
        journey.run(END)
    assert caught.value.code=="navigation_arrival_unmet"
    journey.on_arrived.assert_not_called()


def test_condition_lost_during_final_stance_recheck():
    # Last settle_push frame may invalidate a previously usable target.
    journey=make(Arrival.condition(lambda s:s["pose"]["feet_xyz_cm"][1]==1870),on_arrived=Mock())
    stop_at(journey,(2000,1870,0))
    original=journey.stand
    def stand(*args,**kwargs):
        if kwargs.get("settle_push"):
            journey.session.live=scene((2000,1871,0))
        return original(*args,**kwargs)
    journey.stand=stand
    with pytest.raises(TargetRuntimeError) as caught:
        journey.run(END)
    assert caught.value.code=="navigation_arrival_unmet"
    journey.on_arrived.assert_not_called()


def test_early_hit_then_coast_outside_is_not_success():
    journey=make(Arrival.radius(200))
    journey.nav.update.return_value=route(origin=(2000,2230,0))
    stop_at(journey,(2000,2230,0),END)
    result=journey.run(END)
    assert journey.walk.call_count==2 and result["error_xy_cm"]==0


@pytest.mark.parametrize("why",["air","combat","wrong_floor","old","duplicate","invalid","cursor"])
def test_moving_match_requires_real_control_and_correct_layer(why):
    s=scene((2000,1850,0))
    s.pop("interaction")
    s["stationary"]=False
    policy=Arrival.radius(200,tolerance_z_cm=45)
    assert policy.matches(s,END)
    if why=="air":s["support"]["grounded"]=False
    if why=="combat":s["world"]["in_combat"]=True
    if why=="wrong_floor":s["pose"]["feet_xyz_cm"][2]=46
    if why=="old":s["sample"]["read_ms"]=151
    if why=="duplicate":s["sample"]["duplicate"]=True
    if why=="invalid":s["quality"]="invalid"
    if why=="cursor":s["control"]["cursor_visible"]=True
    assert not policy.matches(s,END)


def test_explicit_fallback_only_reports_coordinate():
    journey=make(Arrival.condition(lambda s:False,fallback_to_point=True))
    stop_at(journey,END)
    assert journey.run(END)["arrival_reason"]=="point_fallback"


def test_callback_cannot_mutate_the_actual_motion_frame():
    def change(s):
        s["pose"].clear()
        return True
    s=scene(START)
    original=deepcopy(s)
    assert Arrival.condition(change).matches(s,END) and s==original
    with pytest.raises(ValueError):
        Arrival.condition(lambda state:"yes").matches(s,END)


def test_no_success_on_a_different_corridor():
    journey=make(Arrival.radius(200),on_arrived=Mock())
    journey.nav.locate.side_effect=lambda p,**kw:dict(**SCOPE,status="ok",route_revision=8,
                                                      surface=1 if kw else 9,feet_cm=p)
    stop_at(journey,(2000,1801,0))
    with pytest.raises(TargetRuntimeError) as caught:
        journey.run(END)
    assert caught.value.code=="navigation_goal_layer"
    journey.on_arrived.assert_not_called()


@pytest.mark.parametrize("policy",[Arrival.radius(500),Arrival.condition(lambda s:s["pose"]["feet_xyz_cm"][0]>=1150)])
def test_real_pc_controller_brakes_early_and_checks_at_rest(monkeypatch,policy):
    # Real policy, follower, simulated host with acceleration/coast, no OS input.
    host=Host()
    session=bridge.SilverCitySession.__new__(bridge.SilverCitySession)
    session.target=NS(binding=NS(pid=host.game_pid),operation=nullcontext)
    session._movement_enabled=session._camera_enabled=True
    session._lock=RLock()
    session.ensure_ready=Mock()
    monkeypatch.setattr(public_walk,"PublicHost",lambda *a:nullcontext(host))
    monkeypatch.setattr(public_walk.background_camera,"input_pid",lambda *a:host.game_pid)
    monkeypatch.setattr(public_walk.PublicWindowDrive,"check_manual_keys",lambda self:None)
    monkeypatch.setattr(public_walk.PublicWindowDrive,"check",lambda self:None)
    monkeypatch.setattr(bridge.background_movement,"stop_channel",lambda *_:nullcontext(None))
    monkeypatch.setattr(public_walk,"MotionSampler",lambda r:MotionSampler(r,clock=lambda:host.now))
    monkeypatch.setattr(bridge,"DriveController",lambda io,**kw:DriveController(io,wait=host.advance,**kw))
    def sample_stand(self,**kw):
        game=FakeSession()
        game.live=scene((host.x,0,100))
        return game
    monkeypatch.setattr(public_navigation.PublicGroundSession,"motion_sampler",sample_stand)
    nav=make().nav
    origin,end=(0.,0.,100.),(1650.,0.,100.)
    result=route(origin)
    result["target"]["feet_cm"]=end
    result["segments"][0].update(corners_cm=[origin,end],length_cm=1650.)
    nav.plan.return_value=result
    report=session.navigate(nav,end,arrival=policy,fast_travel=False,public_host_pid=27,
                            local_avoidance=False,record=False,timeout_ms=12000)
    assert report["ok"] and report["arrival_reason"]==policy.mode
    assert 35<report["error_xy_cm"]<=500
    assert len(report["walks"])==1 and not report["walks"][0]["position_ok"]
    assert report["walks"][0]["release"]["reason"]==policy.mode
    assert not host.axis and not host.held
