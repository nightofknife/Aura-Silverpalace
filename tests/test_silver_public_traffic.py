"""Offline public traffic tests. No host, running game or recorded files required."""

from copy import deepcopy
import gzip
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from plans.silver_city.src.services import public_traffic as public
from plans.silver_city.src.services import public_traffic_scene as scene_api
from plans.silver_city.src.services.environment_query import ROAD_COMPONENT
from plans.silver_city.src.services.environment_scene import SceneError
from plans.silver_city.src.services.local_obstacles import obstacles
from plans.silver_city.src.services.traffic_forecast import bodies


def _car(name="car", **kw):
    result = dict(owner_class="TrafficManager", owner_oid="manager", component_oid=name,
                  component_name=name, component_class=ROAD_COMPONENT, identity_status="resolved",
                  shape="world_aabb", approximate=True, center_cm=[0., 0., 100.], half_cm=[100., 200., 150.],
                  angles_deg=[0., 0., 0.], velocity_cm_s=[0., 0., 0.])
    result.update(kw)
    return result


def _tram():
    def part(name, center, half):
        return _car(name, owner_class="BP_TramBase_C", owner_oid="tram",
                    component_class="Mesh", center_cm=center, half_cm=half)
    return [part("BodyMesh", [0., 0., 300.], [700., 225., 300.]),
            part("DoorMesh", [600., -200., 150.], [150., 80., 150.])]


def _packet(i, parts=(), feet=(0., 254., 0.), step=.1):
    now = 120. + i * step
    scene = dict(time_s=now, map="SP_OW_Main", paused=False)
    player = dict(oid="p-abcdef12-42", center_cm=[*feet[:2], feet[2] + 96.], feet_cm=list(feet),
                  capsule_radius_cm=42., capsule_half_height_cm=96., rotation_deg=[0., 90., 0.],
                  velocity_cm_s=[0., 0., 0.], local_pawn=True, player_controlled=True)
    packet = dict(scope="collision_box", complete=True, scan_limited=False, failed=0, omitted=0,
                  matched=len(parts), rows=deepcopy(list(parts)))
    sample = dict(game_pid=123, scene_epoch=1, sample_seq=i + 1, sample_age_ms=10., time_s=now, map=scene["map"])
    return sample, [scene, player, packet]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(public, "PublicHost", Mock(side_effect=AssertionError("unexpected host")))
    monkeypatch.setattr(scene_api, "_rail_yaw", lambda point: None)


def _predictor():
    return public.PublicTrafficPredictor(map_path="missing-traffic-map-for-test.npz")


def _steady(parts, feet=(0., 254., 0.), step=.1, count=9):
    decoder, predictor = public.SceneDecoder(123, 1), _predictor()
    for i in range(count):
        scene = decoder.decode(*_packet(i, parts, feet, step))
        body, = predictor.update(scene, bodies(scene))
        if i < 8:
            assert not public.is_stationary_bounds(body)
    return decoder, predictor, scene, body


@pytest.mark.parametrize("fault", [
    "stale", "clock", "age", "epoch", "pid", "map", "paused", "controlled", "capsule", "truncated",
    "failed", "omitted", "limited", "count", "duplicate", "shape", "self", "identity", "velocity", "precision",
])
def test_reject_unreliable_scene(fault):
    decoder = public.SceneDecoder(123, 1)
    decoder.decode(*_packet(0, [_car()]))
    sample, rows = _packet(1, [_car()])
    world, player, packet = rows
    first = packet["rows"][0]
    changes = {
        "stale": (sample, "sample_seq", 1), "clock": (sample, "time_s", 0.), "age": (sample, "sample_age_ms", 151),
        "epoch": (sample, "scene_epoch", 2), "pid": (sample, "game_pid", 321), "map": (world, "map", "other"),
        "paused": (world, "paused", True), "controlled": (player, "player_controlled", False),
        "capsule": (player, "capsule_half_height_cm", 1000), "truncated": (packet, "complete", False),
        "failed": (packet, "failed", 1), "omitted": (packet, "omitted", 1), "limited": (packet, "scan_limited", True),
        "count": (packet, "matched", 0), "duplicate": (packet, "rows", [first, first]),
        "shape": (first, "shape", "unknown"), "self": (first, "owner_oid", player["oid"]),
        "identity": (first, "identity_status", "unknown"), "velocity": (first, "velocity_cm_s", [0, None, 1]),
        "precision": (first, "approximate", None),
    }
    target, field, bad = changes[fault]
    target[field] = bad
    if fault == "duplicate":
        packet["matched"] = 2
    with pytest.raises(SceneError):
        decoder.decode(sample, rows)
    assert decoder.decode(*_packet(2, [_car()]))["vehicles"][0]["state"] == "new"


def test_clock_freeze_does_not_count_as_stationary_time():
    decoder, predictor, _, body = _steady([_car()])
    assert public.is_stationary_bounds(body)
    sample, rows = _packet(8, [_car()])
    sample["sample_seq"] += 1
    with pytest.raises(SceneError, match="clock_not_advanced"):
        decoder.decode(sample, rows)
    scene = decoder.decode(*_packet(10, [_car()]))
    body, = predictor.update(scene, bodies(scene))
    assert not public.is_stationary_bounds(body)


def test_separate_road_vehicles_enemy_filter_and_nonvehicle_shapes():
    movers = [_car(name, velocity_cm_s=[0., 500., 0.]) for name in ("a", "b")]
    pawn = _car("pawn", shape="capsule", approximate=False, component_class="CapsuleComponent",
                owner_class="FriendlyNPC", radius_cm=30., half_height_cm=75.)
    parts = movers + [pawn, dict(pawn, component_oid="enemy", owner_class="PatrolNPC"),
                      _car("box", shape="obb", component_class="BoxComponent", angles_deg=[0., 90., 0.]),
                      _car("round", shape="sphere", component_class="SphereComponent", radius_cm=20.)]
    scene = public.SceneDecoder(123, 1).decode(*_packet(0, parts))
    assert scene["coverage"] == dict(half_width_cm=2500, height_pad_cm=1000, complete=True)
    assert scene["intent_status"] == "unavailable" and not scene["traffic_intents"]
    assert [v["component_ids"] for v in scene["vehicles"]] == [["a"], ["b"]]
    assert all(v["heading_known"] and v["yaw_deg"] == 90 for v in scene["vehicles"])
    assert [v.speed for v in bodies(scene)] == [500., 500.]
    assert [(v.component_id, v.kind) for v in obstacles(scene)] == [
        ("pawn", "pawn"), ("box", "object"), ("round", "object")]


@pytest.mark.parametrize("y", [254., 670., 1500.])
def test_stationary_bounds_at_any_distance_never_reduce_forecast(y):
    _, predictor, scene, body = _steady([_car()], feet=(0., y, 0.))
    assert public.is_stationary_bounds(body) and body.motion_stable and body.approximate_geometry
    assert not body.uncertain and body.original.uncertain
    assert not scene["vehicles"][0]["heading_known"]
    assert body.current_gap(scene["player"]) == y - 242.
    assert body.current_gap(dict(scene["player"], feet_cm=[0., 0., 280.])) is None
    assert predictor.last[0]["stationary_departure"] == (y == 254.)
    assert predictor.last[0]["motion_stable"]
    times = np.array([0., .5, 1., 2.5])
    np.testing.assert_allclose(body.restart_padding_cm(times), 43. * np.minimum(times, 2.15)**2)
    xyz = np.array([[0., y, 0.], [0., -y, 0.], [0., -y, 0.], [0., -y, 1000.]])
    before = body.original.forecast(xyz, times, 42., 192., slack_s=.14)
    after = body.forecast(xyz, times, 42., 192., slack_s=.14)
    assert np.all(after <= before)
    assert after[2] == pytest.approx(y - 242. - 86. - 43. * 1.14**2)
    assert after[-1] == np.inf


def test_departure_cannot_cross_or_reduce_near_gap():
    _, _, scene, body = _steady([_car()])
    player = scene["player"]
    assert body.opening([[0., 270., 0.]], player)
    assert not body.opening([[0., 258., 0.]], player)
    assert not body.opening([[0., 253., 0.], [0., 300., 0.]], player)
    assert not body.opening([[0., 300., 0.], [0., 280., 0.]], player)
    assert not body.opening([[0., -500., 0.]], player)
    assert not body.opening([[0., 300., 0.]], dict(player, feet_cm=[0., 241., 0.]))


def test_preserve_snapshot_but_drop_stationary_status_on_native_restart():
    decoder, predictor, scene, body = _steady([_car()])
    held = deepcopy(body)
    assert held.current_gap(scene["player"]) == 12.
    car = _car(velocity_cm_s=[0., 110., 0.])
    scene = decoder.decode(*_packet(9, [car]))
    current, = predictor.update(scene, bodies(scene))
    assert not public.is_stationary_bounds(current) and current.speed == 110.
    assert not predictor.last[0]["motion_stable"]
    assert held.motion_stable and held.speed == 0.


def test_count_multiple_cars_in_one_frame_separately():
    decoder, predictor = public.SceneDecoder(123, 1), _predictor()
    for i in range(9):
        scene = decoder.decode(*_packet(i, [_car("close"), _car("far", center_cm=[900., 0., 100.])]))
        predictor.update(scene, bodies(scene))
    report = predictor.report()
    assert report["stationary_bounds_frames"] == 1 and report["stationary_bounds_samples"] == 2
    assert report["stationary_departure_frames"] == report["stationary_departure_samples"] == 1


@pytest.mark.parametrize("reason", ["time", "skip", "position", "resize", "velocity", "owner", "overlap", "epoch"])
def test_cancel_confirmed_status_immediately(reason):
    decoder, predictor, _, body = _steady([_car()])
    assert public.is_stationary_bounds(body)
    car = _car()
    if reason == "position":
        car["center_cm"][0] += 1.
    if reason == "resize":
        car["half_cm"][1] += 5.
    if reason == "velocity":
        car["velocity_cm_s"][2] = 20.
    if reason == "owner":
        car["owner_oid"] = "new"
    sample, rows = _packet(10 if reason == "skip" else 9, [car], (0., 240. if reason == "overlap" else 254., 0.))
    if reason == "time":
        rows[0]["time_s"] = sample["time_s"] = 121.06
    scene = decoder.decode(sample, rows)
    if reason == "epoch":
        scene["sample"]["generation"] += 1
    body, = predictor.update(scene, bodies(scene))
    assert not public.is_stationary_bounds(body)
    assert body.uncertain


def test_require_duration_and_reset_on_disappearance():
    decoder, predictor, _, body = _steady([_car()], step=.05, count=12)
    assert not public.is_stationary_bounds(body)
    scene = decoder.decode(*_packet(12, [], step=.05))
    assert predictor.update(scene, bodies(scene)) == [] and predictor.last == []
    scene = decoder.decode(*_packet(13, [_car()], step=.05))
    body, = predictor.update(scene, bodies(scene))
    assert not public.is_stationary_bounds(body)


def test_tram_uses_union_of_all_parts_and_resets_for_a_moving_door():
    decoder, predictor, scene, body = _steady(_tram(), feet=(0., 600., 0.))
    assert public.is_stationary_bounds(body) and body.kind == "tram"
    assert not list(obstacles(scene))
    np.testing.assert_allclose(body.world_center_cm, [25., -27.5, 300.])
    np.testing.assert_allclose(body.world_half_cm, [725., 252.5, 300.])
    assert body.current_gap(scene["player"]) == 333.
    parts = _tram()
    parts[1]["center_cm"][0] += 15.
    scene = decoder.decode(*_packet(9, parts, (0., 600., 0.)))
    body, = predictor.update(scene, bodies(scene))
    assert not public.is_stationary_bounds(body)


def test_no_stopped_tram_from_one_door_or_on_restart_without_native_velocity():
    _, _, scene, body = _steady(_tram()[1:], feet=(0., 600., 0.))
    assert "tram_parts_only" in scene["issues"]
    assert body.uncertain and not public.is_stationary_bounds(body)
    decoder, predictor, _, body = _steady(_tram(), feet=(0., 600., 0.))
    assert public.is_stationary_bounds(body)
    parts = _tram()
    for part in parts:
        part["center_cm"][0] += 50.
    scene = decoder.decode(*_packet(9, parts, (0., 600., 0.)))
    body, = predictor.update(scene, bodies(scene))
    assert not public.is_stationary_bounds(body) and body.speed == pytest.approx(500.)
    assert scene["vehicles"][0]["trend"]["velocity_source"] == "displacement"


def test_slope_growth_does_not_move_rail_pivot_or_shrink_vertical_occupancy():
    decoder = public.SceneDecoder(123, 1)
    chassis = _tram()[0]
    chassis.update(component_class="StaticMeshComponent", center_cm=[0., 0., 1242.])
    for index, half_z in enumerate((239., 360., 371.)):
        chassis["half_cm"][2] = half_z
        scene = decoder.decode(*_packet(index, [chassis]))
        body, = bodies(scene)
        assert body.poses[0][2] == 1002.
        assert body.extent[2:] == (240. - half_z, 240. + half_z)
        assert body.current_gap(dict(scene["player"], feet_cm=[0., 0., 900. - 192.])) == (
            None if index == 0 else -42.)


class _Host:
    def __init__(self, replies, *, epoch=1, schema="2026-12-27.22"):
        self.replies = iter(replies)
        self.calls = []
        self.closed = False
        self.epoch = epoch
        self.info = dict(schema_version=schema, game_version="1.0.0.41", session_id="not-for-output")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.closed = True

    def request(self, method, params, *, timeout):
        self.calls.append((method, params, timeout))
        response = next(self.replies)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.mark.parametrize("kwargs", [dict(epoch=2), dict(schema="old")])
def test_schema_or_epoch_change_closes_before_read(monkeypatch, kwargs):
    host = _Host([], **kwargs)
    monkeypatch.setattr(public, "PublicHost", lambda game, pid: host)
    with pytest.raises(SceneError), public.PublicTrafficReader(123, 456, 1):
        pytest.fail("unverified session")
    assert host.closed and not host.calls


def test_batch_and_diagnostic_replay(monkeypatch):
    archive = BytesIO()
    gzip_open = gzip.open
    monkeypatch.setattr(public.gzip, "open", lambda path, *a, **kw: gzip_open(archive, *a, **kw))
    car = _car("cc.s-0123456789abcdef.1.42")
    frames = [_packet(i, [car]) for i in range(9)]
    bad = _packet(9, [car])
    bad[1][2]["omitted"] = 1
    host = _Host(frames + [bad])
    monkeypatch.setattr(public, "PublicHost", lambda game, pid: host)
    predictor = _predictor()
    choice = SimpleNamespace(mode="yield", reason="blocked", kind="road", conflict_cm=5.)
    with public.PublicTrafficReader(123, 456, 1, ".") as reader:
        for _ in range(9):
            scene = reader.read()
            predictor.update(scene, bodies(scene))
            reader.observe_plan(choice, elapsed_ms=11.9, predictions=predictor.last)
        rejected = reader.read()
        assert rejected["quality"] == "unavailable" and rejected["player"] is None
        assert rejected["components"] is rejected["vehicles"] is None
        reader.observe_plan(None, reason=rejected["issues"], elapsed_ms=12., predictions=predictor.last)
    assert host.closed and len(host.calls) == 10
    assert all(method == "data.batch" and timeout == .28 for method, _, timeout in host.calls)
    assert [i["method"] for i in host.calls[0][1]["items"]] == ["scene.get", "player.get", "collision.nearby"]
    assert host.calls[0][1]["items"][-1]["args"] == dict(radius_cm=2500, max_dz_cm=1000, limit=64)
    assert reader.report()["accepted"] == 9 and reader.report()["issues"] == {"truncated": 1}
    assert reader.report()["min_gap_cm"] == {"road": 12.}
    assert reader.logfile.match("traffic-*.jsonl.gz")
    text = gzip.decompress(archive.getvalue()).decode("utf8")
    assert all(token not in text for token in ("not-for-output", "s-0123456789abcdef", "p-abcdef12-"))
    rows = [json.loads(line) for line in text.splitlines()]
    assert [r["kind"] for r in rows] == ["start"] + 10 * ["frame", "plan"] + ["end"]
    assert rows[-1]["report"] == reader.report()
    assert rows[-2]["predictions"] == [] and rows[-2]["reason"] == ["truncated"]
    assert rows[-4]["predictions"][0]["motion_stable"]
    assert rows[-4]["predictions"][0]["approximate_geometry"]
    for frame, plan in zip(rows[1:-1:2], rows[2:-1:2]):
        assert frame["seq"] == plan["seq"] == frame["sample"]["sample_seq"]
        if plan["valid"]:
            assert frame["key"][0]["component_id"] == frame["collision"]["rows"][0]["component_oid"]
            assert frame["vehicles"][0]["component_ids"] == [frame["key"][0]["component_id"]]
            assert frame["collision"]["rows"][0]["half_cm"] == car["half_cm"]
            assert frame["key"][0]["xy_gap_cm"] == 12.
    with pytest.raises(RuntimeError):
        reader.read()


def test_transport_failure_never_reuses_last_observation(monkeypatch):
    host = _Host([_packet(0, [_car()]), OSError("unavailable")])
    monkeypatch.setattr(public, "PublicHost", lambda game, pid: host)
    with public.PublicTrafficReader(123, 456) as reader:
        assert reader.read()["quality"] == "partial"
        with pytest.raises(OSError):
            reader.read()
        assert reader.last is None
        assert reader.report()["issues"] == {"OSError": 1}
        assert reader.logfile is None
    assert host.closed
