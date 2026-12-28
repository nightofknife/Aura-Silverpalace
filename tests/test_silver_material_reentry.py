"""V9 planning and simulated, bound host receipts only. Never open a live session."""
from contextlib import nullcontext
from math import cos, degrees, dist, sin
from shutil import which
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_reentry as edge
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION, FastestPlanner


ORIGIN, GOAL = (0, 0, 0), (1000, 0, 80)


class Mesh:
    info = dict(map_id="SP_OW_Main", mesh_revision="v9", agent=dict(radius_m=.42))

    def __init__(self):
        self.near = dict(status="ok", surface=1, region=7, feet_cm=[12, 0, 0])
        self.end = dict(status="ok", surface=2, region=7, feet_cm=[1000, 0, 0],
                        arrival="settled", require_grounded=True)
        self.leg = dict(kind="walk", corners_cm=[self.near["feet_cm"], [105, 0, 0], self.end["feet_cm"]],
                        end=self.end)
        self.route = dict(status="ok", route_style="fastest", route_revision=2, mesh_revision="v9",
                          motion=dict(predicted_arrival=True), start=self.near, target=self.end, segments=[self.leg])
        self.trace = dict(status="ok", mesh_revision="v9", route_revision=2, start_region=7, end_region=7)
        self.extra = []

    def locate(self, point, **options):
        if not options:
            return {"status": "outside_coverage"}
        return self.near if point == ORIGIN else self.end

    def surfaces(self, point, **options):
        if point == ORIGIN:
            return dict(status="ok", candidates=[self.near])
        if point[0] < 12:
            return dict(status="outside_coverage")
        return dict(status="ok", candidates=[dict(surface=1, region=7, feet_cm=point), *self.extra])

    def plan(self, start, goal, **options):
        assert options == dict(grounded=True, route_style="fastest", capabilities=[],
                               max_transfers=0, via_devices=None, rolling_walk=True)
        assert start == self.near["feet_cm"] and goal == self.end["feet_cm"]
        return self.route

    def ground_trace(self, revision, points):
        assert revision == 2 and points[1] == [15, 0, 0] and points[-1] == [180, 0, 0]
        return dict({"heights_cm": [0] * len(points)}, **self.trace)


@pytest.fixture
def rig(monkeypatch):
    now = [0.]
    monkeypatch.setattr(edge, "monotonic", lambda: now[0])
    monkeypatch.setattr(edge, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    host = NS(pid=10, game_pid=20, epoch=8, info=dict(
        control_ready=True, write_ready=True, write_methods=["control.start", "control.stop"],
        continuous_move=dict(version=1, mode="continuous_move", supported=True, owns_sprint=False,
                             min_lease_ms=20, max_lease_ms=150, unchanged="renew_only")))
    sampler = NS(reader=NS(host=host))
    movement = NS(epoch=8, pid=10, guard=NS(pid=20), ground_samples=Mock(return_value=nullcontext((sampler, 8))))
    status = dict(control_active=False, control_owned=False, control_faulted=False, held_actions=[])
    sample = dict(sample_age_ms=10, scene_epoch=8, game_pid=20, map="SP_OW_Main")
    world = dict(in_combat=False, paused=False, map="SP_OW_Main", world_state=1)
    player = dict(local_pawn=True, player_controlled=True, grounded=True, falling=False, cursor_visible=False,
                  move_input_ignored=False, look_input_ignored=False, feet_cm=ORIGIN, velocity_cm_s=[0]*3,
                  capsule_radius_cm=42)
    camera = dict(rotation_deg=[0, 90, 0])
    game = dict(available=True, can_act=True, move_input_ignored=False, in_execute_skill=False,
                ultimate_sequence=False, running_skill_active=False)
    owner = dict(can_acquire=True, active=False, owned=False, held_actions=[])
    box = dict(scope="collision_box", complete=True, scan_limited=False, rows=[], failed=0, omitted=0, matched=0)
    batch = sample, [world, player, camera, dict(game_state=game, control=owner), box]
    lease = dict(active=True, move_mode="continuous_move", look_mode="axis", seq=1, control_id="only-owner")
    released = dict(released=True, active=False)
    r = NS(nav=Mesh(), movement=movement, host=host, check=Mock(), stand=Mock(return_value=(48, 1, 0)),
           sample=sample, world=world, player=player, camera=camera, game=game, owner=owner, box=box, lease=lease,
           status=status, released=released, final=dict(status), events=[], writes=[])

    def request(method, params):
        r.events.append(method)
        if method == "session.status":
            return r.final if r.writes else r.status
        if method == "data.batch":
            assert [it["method"] for it in params["items"]] == [
                "scene.get", "player.get", "camera.get", "input.bindings", "collision.nearby"]
            return batch
        r.writes.append(params)
        if method == "control.start":
            return r.lease
        assert method == "control.stop" and params == {"control_id": "only-owner"}
        return r.released

    host.request = request
    r.run = lambda: edge.recover(r.nav, movement, ORIGIN, GOAL, r.stand, r.check)
    return r


@pytest.mark.parametrize("actual", [(48, 1, 0), (1, 0, 0), ORIGIN])
def test_one_camera_relative_step_then_only_measured_feet_even_if_still_outside(rig, actual):
    rig.stand.return_value = actual
    assert rig.run() is actual
    assert rig.events == ["session.status", "data.batch", "control.start", "control.stop", "session.status"]
    step = rig.writes[0]
    assert step == dict(right=pytest.approx(-.4), forward=pytest.approx(0), pitch=0, yaw=0,
                        move_mode="continuous_move", lease_ms=150)
    rig.stand.assert_called_once_with()


@pytest.mark.parametrize("section,changes", [
    ("near", dict(status="surface_ambiguous")), ("near", dict(feet_cm=[43, 0, 0])),
    ("near", dict(feet_cm=[12, 0, -10])), ("end", dict(region=8)), ("end", dict(feet_cm=[1000, 0, 60])),
    ("route", dict(motion={"predicted_arrival": False})), ("route", dict(segments=[{}, {}])),
    ("leg", dict(kind="SMHook")), ("leg", dict(corners_cm=[[12, 0, 0], [20, 100, 0]])),
    ("trace", dict(status="blocked")), ("trace", dict(route_revision=3)), ("trace", dict(end_region=8)),
    ("trace", dict(heights_cm=[0]*34 + [7])),
])
def test_ambiguous_or_unverified_walk_declines_before_opening_host(rig, section, changes):
    getattr(rig.nav, section).update(changes)
    assert rig.run() is ORIGIN
    rig.movement.ground_samples.assert_not_called()


def test_unique_entry_is_required_and_covered_start_is_left_to_normal_planning(rig):
    rig.nav.extra = [dict(surface=2, region=7, feet_cm=[15, 0, 0])]
    assert rig.run() is ORIGIN
    rig.nav.locate = Mock(return_value=rig.nav.near)
    assert rig.run() is ORIGIN
    rig.movement.ground_samples.assert_not_called()


@pytest.mark.parametrize("section,changes", [
    ("sample", dict(sample_age_ms=101)), ("sample", dict(sample_age_ms=None)), ("world", dict(in_combat=True)),
    ("game", dict(can_act=False)), ("player", dict(feet_cm=[12, 0, 0])), ("player", dict(grounded=False)),
    ("player", dict(velocity_cm_s=[5, 0, 0])), ("player", dict(capsule_radius_cm=26)),
    ("camera", dict(rotation_deg=[0, float("nan"), 0])), ("owner", dict(can_acquire=False)),
    ("owner", dict(held_actions=["F"])), ("status", dict(control_owned=True)),
    ("box", dict(complete=False)), ("box", dict(scan_limited=True)), ("box", dict(matched=1, rows=[{}])),
])
def test_non_idle_or_obstructed_scene_never_submits_input(rig, section, changes):
    getattr(rig, section).update(changes)
    assert rig.run() is ORIGIN
    assert not rig.writes
    rig.stand.assert_not_called()


@pytest.mark.parametrize("field", ["pid", "game_pid", "epoch"])
def test_changed_binding_is_fatal(rig, field):
    setattr(rig.host, field, 999)
    with pytest.raises(TargetRuntimeError) as error:
        rig.run()
    assert error.value.code == "material_session" and not rig.events


def test_changed_sample_epoch_is_fatal_before_input(rig):
    rig.sample["scene_epoch"] += 1
    with pytest.raises(TargetRuntimeError) as error:
        rig.run()
    assert error.value.code == "material_session" and not rig.writes


@pytest.mark.parametrize("active", [False, True])
def test_manual_takeover_propagates_and_only_our_lease_is_released(rig, active):
    def check():
        if ("control.start" if active else "data.batch") in rig.events:
            raise TargetRuntimeError("takeover", "Esc")
    rig.check.side_effect = check
    with pytest.raises(TargetRuntimeError) as error:
        rig.run()
    assert error.value.code == "takeover"
    assert rig.events[2:] == (["control.start", "control.stop", "session.status"] if active else [])
    rig.stand.assert_not_called()


@pytest.mark.parametrize("section,changes", [
    ("lease", dict(control_id="")), ("lease", dict(move_mode="unknown")), ("lease", dict(seq=2)),
    ("released", dict(released=False)), ("final", dict(held_actions=["F"])), ("final", dict(control_active=True)),
])
def test_unknown_receipt_is_fatal_no_retry_no_foreign_stop(rig, section, changes):
    getattr(rig, section).update(changes)
    with pytest.raises(TargetRuntimeError) as error:
        rig.run()
    assert error.value.code == "input_result_unknown"
    assert rig.events.count("control.start") == 1
    assert rig.events.count("control.stop") == int(bool(rig.lease["control_id"]))
    rig.stand.assert_not_called()


@pytest.mark.parametrize("lost", ["control.start", "control.stop"])
def test_lost_acknowledgment_aborts_without_retry(rig, lost):
    request = rig.host.request
    missing = TargetRuntimeError("input_result_unknown", "unknown")

    def disconnected(method, params):
        result = request(method, params)
        if method == lost:
            raise missing
        return result

    rig.host.request = disconnected
    with pytest.raises(TargetRuntimeError) as error:
        rig.run()
    assert error.value is missing
    assert rig.events[-1] == lost and rig.events.count(lost) == 1
    rig.stand.assert_not_called()


@pytest.mark.parametrize("invalid", ["missing", "epoch", "cancelled"])
def test_invalid_final_stance_cannot_be_replaced_by_the_predicted_position(rig, invalid):
    def read():
        assert rig.events[-2:] == ["control.stop", "session.status"]
        if invalid == "cancelled":
            raise TargetRuntimeError("movement_interrupted", "Esc")
        if invalid == "epoch":
            rig.movement.epoch += 1
            return 45, 0, 0
        return None
    rig.stand.side_effect = read
    with pytest.raises(TargetRuntimeError) as error:
        rig.run()
    assert error.value.code == ("movement_interrupted" if invalid == "cancelled" else "material_session")
    rig.stand.assert_called_once_with()
    assert rig.events.count("control.start") == 1


@pytest.mark.skipif(not which("node") or not (DEFAULT_PC_NAVIGATION / "navigation-index.json").is_file(),
                    reason="Requires the local PC V9 package and its offline Node worker")
def test_recorded_v9_edges_enter_the_predicted_walk_corridor():
    cases = [
        ((154807, 18479, 31340), (154994, 17571, 31338), -167.91),
        ((56554.716429068, 95681.395146182, 35943.272052364), (53795, 94093, 36108), 133.74),
    ]
    with FastestPlanner(actor=FixedWalker(), rollout_workers=0) as nav:
        for origin, toward, angle in cases:
            assert nav.locate(origin)["status"] == "outside_coverage"
            heading, radius = edge._heading(nav, origin, toward, lambda: None)
            assert degrees(heading) == pytest.approx(angle, abs=.1)
            entry = [origin[0]+radius*cos(heading), origin[1]+radius*sin(heading), origin[2]]
            # The following positions are offline probes only. recover() can
            # return one of them solely if stand() measured that position.
            hit = nav.locate(entry)
            assert hit["status"] == "ok" and dist(hit["feet_cm"], entry) < 5
            goal = nav.locate([*toward[:2], origin[2]], snap_xy_cm=175, snap_z_cm=40)
            route = nav.plan(hit["feet_cm"], goal["feet_cm"], **edge.plan_options((), ()))
            assert route["status"] == "ok" and route["motion"]["predicted_arrival"] is True
            assert [leg["kind"] for leg in route["segments"]] == ["walk"]
