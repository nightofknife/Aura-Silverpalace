"""Offline public-stand handoff checks using the last white-sand approach geometry."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import device_travel as dt, material_collection as mc
from plans.silver_city.src.services import material_routes as routes, public_navigation as public


POINT = mc.Point(1404003, routes.SAND, (132663, 64272, 33995), 1, 2, 3)
START = (131835.81, 64597.92, 32988.86)
GOAL = (131933., 64382.17, 32988.)
FEET = (131941.05, 64366.09, 32988.86)
CENTER = (*FEET[:2], FEET[2] + 96)
EPOCH = 7


def snapshot(center=CENTER, pawn=42, n=14):
    return mc.Snapshot(pawn, center, {POINT.item:n}, {POINT.id:"A"})


def state(feet, observed_at, idle=True):
    return dict(quality="ready", stationary=True,
                pose=dict(feet_xyz_cm=feet, character_xyz_cm=(*feet[:2], feet[2]+96)),
                sample=dict(source="live", generation=EPOCH, game_time_s=observed_at, center_source="player", read_ms=9),
                world=dict(map_id="SP_OW_Main", in_combat=False), support=dict(grounded=True, falling=False),
                control=dict(context="world", can_move=True, can_look=True, local_pawn=True,
                             player_controlled=True, paused=False, cursor_visible=False),
                interaction=dict(evidence=dict(normal=True, busy=False, input_idle=idle,
                                 source="public:scene.get+input.bindings", observed_at=observed_at)))


@pytest.fixture
def setup(monkeypatch):
    clock = NS(now=100.)
    monkeypatch.setattr(mc, "monotonic", lambda:clock.now)
    guard = NS(pid=101, service=dict(generation=8), check_manual_keys=Mock())
    nav = NS(height=192., stand=Mock(side_effect=[START, FEET]), previous={POINT.id:START},
             visible=Mock(return_value=True))
    nav.plan = Mock(return_value=(routes.Trip(routes.Approach(GOAL, 1, True), None, (), 2.), None))
    monkeypatch.setattr(mc, "MaterialNavigator", lambda *args: nav)
    io = NS()
    run = mc.MaterialRun(io, object(), guard, [POINT], {POINT.item:1}, public_host_pid=202)
    run.first = run.latest = snapshot((*START[:2],START[2]+96))
    observed = Mock(side_effect=[snapshot(),snapshot()])
    grab = Mock()
    grab.return_value.run.return_value = "bag_increased"
    monkeypatch.setattr(mc, "observe", observed)
    monkeypatch.setattr(mc, "Grab", grab)
    markers = Mock()
    monkeypatch.setattr(mc.timing, "mark", markers)
    scenario = NS(run=run, nav=nav, guard=guard, observed=observed, grab=grab, markers=markers,
                  clock=clock, idle=True, final_time=100.36, mutate=lambda _:None, elapsed=100.4)
    route = dict(status="ok", start=dict(requested_cm=START), segments=[{}],
                 target=dict(feet_cm=GOAL, radius_xy_cm=35, tolerance_z_cm=35))
    planner = NS(info=dict(map_id="SP_OW_Main"), plan=Mock(return_value=route),
                 locate=Mock(return_value={"surface":7}))
    monkeypatch.setattr(dt, "first_leg", lambda *a,**kw:(object(), None))
    monkeypatch.setattr(dt, "at_destination", lambda *a:True)
    def navigate(planner, goal, **kwargs):
        host = NS(pid=202, game_pid=101, epoch=EPOCH)
        trip = dt.DeviceTravel(NS(host=host), planner, check=Mock(), on_event=kwargs["on_event"])
        trip.stand = Mock(side_effect=[state(START,99.2), state(START,99.6),
                                       state(FEET,scenario.final_time,scenario.idle)])
        def walk(*args):
            report = dict(released=True, stationary=True, system_input=False, background=True,
                          after=dict(feet_xyz_cm=FEET))
            trip.walks.append(report)
            trip.emit("walk_end",report=report)
            clock.now = scenario.elapsed
        trip.walk = walk
        result = trip.run(goal)
        scenario.mutate(result)
        return result
    io.navigate = navigate
    nav.travel = lambda trip,start: run.movement.ground(planner,trip.goal.feet,timeout_ms=5000,on_event=None)
    scenario.visit = lambda attempt=1: run.visit(POINT,run.first.position,attempt)
    return scenario


def test_final_public_three_frame_stand_reused_once_after_fresh_inventory(setup):
    assert setup.visit() == "bag_increased"
    setup.nav.stand.assert_called_once()
    assert setup.observed.call_count == 2
    setup.nav.visible.assert_called_once_with(POINT, FEET)
    setup.grab.return_value.run.assert_called_once()
    setup.markers.assert_any_call("arrival_stand_reused", age_ms=40.0)
    assert setup.run._arrival_feet(snapshot()) == FEET
    assert setup.nav.stand.call_count == 2


@pytest.mark.parametrize("case", ["expired","past_visit","future","agent","game","epoch","missing",
                                  "busy","handoff","release","changed_pose","missing_height","displacement",
                                  "after_transfer","during_scan"])
def test_uncertain_receipt_falls_back_to_live_stand(setup, case):
    if case == "expired":
        setup.elapsed = 100.52
    if case == "past_visit":
        setup.final_time, setup.elapsed = 99.99,100.08
    if case == "future":
        setup.final_time = 100.46
    if case == "busy":
        setup.idle = False
    if case == "displacement":
        setup.observed.side_effect = [snapshot(),snapshot((CENTER[0]+2,*CENTER[1:]))]
    if case == "during_scan":
        def delayed(*args):
            if setup.observed.call_count == 2:
                setup.clock.now += .2
            return snapshot()
        setup.observed.side_effect = delayed
    def alter(result):
        if case in ("agent","game","epoch"):
            result["public_stop"][dict(agent="host_pid", game="game_pid", epoch="epoch")[case]] += 1
        elif case == "missing":
            result.pop("public_stop")
        elif case == "handoff":
            result["walks"][-1]["handoff"] = {"input":"pending"}
        elif case == "release":
            result["walks"][-1]["released"] = False
        elif case == "changed_pose":
            result["walks"][-1]["after"]["feet_xyz_cm"] = START
        elif case == "missing_height":
            result["after"].pop("character_xyz_cm")
        elif case == "after_transfer":
            result["transfers"].append({"status":"unknown"})
    setup.mutate = alter
    assert setup.visit() == "bag_increased"
    assert setup.nav.stand.call_count == 2
    assert not any(c.args[0]=="arrival_stand_reused" for c in setup.markers.call_args_list)


def test_cancellation_between_scan_and_arrival_prevents_grab(setup):
    def cancel(*_):
        if setup.observed.call_count == 2:
            setup.guard.check_manual_keys.side_effect = TargetRuntimeError("movement_interrupted","cancel")
        return snapshot()
    setup.observed.side_effect = cancel
    with pytest.raises(TargetRuntimeError, match="cancel"):
        setup.visit()
    setup.grab.assert_not_called()


def test_role_change_after_ground_arrival_prevents_grab(setup):
    setup.observed.side_effect = [snapshot(),snapshot(pawn=43)]
    with pytest.raises(TargetRuntimeError) as exc:
        setup.visit()
    assert exc.value.code == "material_player"
    setup.grab.assert_not_called()


def test_bag_already_credited_prevents_grab(setup):
    setup.observed.side_effect = [snapshot(),snapshot(n=15)]
    assert setup.visit() == "quota_reached"
    setup.grab.assert_not_called()


def test_stand_reuse_still_checks_final_visibility(setup):
    setup.nav.visible.return_value = False
    assert setup.visit() == "arrival_occluded"
    setup.grab.assert_not_called()


@pytest.mark.parametrize("delay,reads", [(0.01,1),(.12,2)])
def test_early_stop_reuses_fresh_bag_but_still_observes_stand(setup, delay, reads):
    def delayed(*_):
        setup.clock.now += delay
        return snapshot()
    setup.observed.side_effect = delayed
    assert setup.visit(attempt=0) == "bag_increased"
    assert setup.nav.stand.call_count == 2
    assert setup.observed.call_count == reads


@pytest.mark.parametrize("control,idle", [
    (dict(can_acquire=True,owned=False,active=False,held_actions=[]),True),
    (dict(can_acquire=True,owned=True,active=False,held_actions=[]),False),
    (dict(can_acquire=True,owned=False,active=False,held_actions=["forward"]),False),
    ({},False),
])
def test_public_proof_reuses_same_bound_read(monkeypatch,control,idle):
    monkeypatch.setattr(public, "monotonic", lambda:100.)
    monkeypatch.setattr(public, "decode_motion", lambda *args:(object(),{}))
    host = NS(game_pid=101,epoch=EPOCH,read=Mock(return_value=(
        {"sample_age_ms":20.}, [{},{},{},dict(control=control)])))
    reader = public._StandReader(host)
    reader.read()
    host.read.assert_called_once_with("scene.get","player.get","camera.get","input.bindings")
    assert reader.evidence["input_idle"] is idle and reader.evidence["observed_at"] == 99.98
