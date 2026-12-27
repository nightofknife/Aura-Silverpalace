"""Offline tests only. No client, input, bridge or game window needed."""

from copy import deepcopy
from pathlib import Path
import shutil
from unittest.mock import Mock, patch

import numpy as np
import pytest

from plans.silver_city.motion._native import BUILD, LIBRARY
from plans.silver_city.pc_motion.profile import DEFAULT_PC
from plans.silver_city.src.services.device_navigation import first_leg
from plans.silver_city.src.services.device_travel import DeviceTravel
from plans.silver_city.src.services.navigation_planner import FastestPlanner
from plans.silver_city.src.services.navigation_time import MotionScorer
from plans.silver_city.src.services.route_actor import RouteActor

PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"
V7 = PLAN / "data/extracted/pc-1.0.0.28/navigation-obstacles-v7"
HAS_MODEL = DEFAULT_PC.is_file() and (BUILD / LIBRARY).is_file()
HAS_MAP = (
    (V7 / "navigation-rapid-ascents.json").is_file()
    and shutil.which("node")
    and (PLAN / "map-viewer/node_modules/recast-navigation").is_dir()
)


def straight(length=5000, yaw=0):
    return dict(
        points=[[0, 0, 0], [length, 0, 0]],
        heights=[[0, 0]],
        radius=35,
        tolerance=20,
        pose=[yaw, 0, 0, 0, 0, "Run"],
    )


@pytest.mark.skipif(not HAS_MODEL, reason="Needs local PC motion tables and FlatMotion")
def test_uses_actor_kinematics_and_does_not_modify_live_memory():
    actor = RouteActor()
    actor.memory[:] = 0.75
    scorer = MotionScorer(actor)
    aligned, reversed_start = straight(), straight(yaw=170)
    batch = scorer.evaluate([aligned, reversed_start, aligned])
    a, b, repeat = batch["results"]
    assert a == repeat and batch["cached"] == 1
    assert batch["actor"] == actor.name
    assert a["status"] == "reached"
    assert b["seconds"] > a["seconds"]
    assert len(a["trace"]) > 30 and a["ticks"] > 20
    assert a["end_error_cm"] <= aligned["radius"]
    np.testing.assert_array_equal(actor.memory, np.full(64, 0.75, dtype=np.float32))


@pytest.mark.skipif(not HAS_MODEL, reason="Needs local PC motion tables and FlatMotion")
def test_early_wall_rejection_does_not_poison_later_requests():
    scorer = MotionScorer()
    leg = straight(8000)
    blocked = scorer.evaluate([leg], check=lambda index, trace: False)
    assert blocked["results"][0]["status"] == "blocked"
    second = scorer.evaluate([leg])
    assert second["cached"] == 0
    assert second["results"][0]["ticks"] > blocked["results"][0]["ticks"]
    bad = dict(leg, heights=[[0, 9000, 0]])
    assert scorer.evaluate([bad])["results"][0]["status"] == "invalid_walk"


@pytest.mark.skipif(not HAS_MODEL, reason="Needs local PC motion tables and FlatMotion")
def test_parallel_scores_preserve_probe_rejections_order_and_cold_start_cache():
    from plans.silver_city.src.services.route_rollouts import open_workers
    pytest.importorskip("joblib.externals.loky")
    actor = RouteActor()
    pool = open_workers(actor, "Munin", 2)
    assert pool is not None
    try:
        cases = [straight(9200), straight(5600, yaw=24), straight(9200)]
        serial, concurrent = MotionScorer(actor), MotionScorer(actor, pool=pool)
        def compare(scorer):
            checked = []
            def probe(i, trace):
                checked.append((i, trace))
                return i != 0
            return scorer.evaluate(cases, check=probe), checked
        a, b = compare(serial), compare(concurrent)
        assert a == b
        assert a[0]["results"][0]["status"] == "blocked"
        assert a[0]["results"][2]["status"] == "reached"
        assert concurrent.pool is pool
        assert concurrent.evaluate(cases)["cached"] == 3
    finally:
        pool.shutdown(wait=True, kill_workers=True)


@pytest.fixture(scope="module")
def worker():
    if not (HAS_MAP and HAS_MODEL):
        pytest.skip("Needs the PC v7 mesh, Recast and PC motion data")
    # The measured 30142 landing and the actor time comparisons belong to v7.
    with FastestPlanner(V7) as nav:
        yield nav


def test_pc_walk_matches_active_geometric_profile_and_rejects_stale(worker):
    p = [141354.333714, 18957.82866, 31870.257466]
    goal = [142625, 18755, 31870]
    nav = worker
    actor = RouteActor()
    trip = DeviceTravel(None, nav, check=lambda: None, actor=actor)
    assert trip.options["route_style"] == "fastest"
    with pytest.raises(ValueError):
        nav.bind_actor(Mock(name="different"))
    route = nav.plan(p, goal, camera_yaw=1, capabilities=[])
    assert route["status"] == "ok"
    assert route["motion"]["actor"] == actor.name
    assert route["cost_model"] == "pc_actor"
    assert route["route_style"] == "fastest"
    assert route["estimated_seconds"] == pytest.approx(sum(s["estimated_seconds"] for s in route["segments"]))
    direct, action = first_leg(route, nav)
    assert not action
    legacy, _ = first_leg(dict(route, route_style="stable"), nav)
    assert direct == legacy
    copy = deepcopy(route)
    copy["segments"][0]["corners_cm"][-1][0] += 250
    with pytest.raises(ValueError):
        first_leg(copy, nav)
    nav.cancel()
    with pytest.raises(ValueError, match="Stale"):
        first_leg(route, nav)
    fresh = nav.plan(p, goal, camera_yaw=1, capabilities=[])
    assert fresh["motion"]["cached"] >= 1


def test_pc_ascent_time_selection_and_landing_token(worker):
    nav = worker
    link = nav.rapid_ascents(30142)["links"][0]
    key = link["link_id"]
    start = [135696.239388, 20201.375437, 33242.505122]
    goal = [138828.7, 19425.4, 34323.8]
    route = nav.plan(start, goal, via_devices=[key], camera_yaw=89, camera_pitch=5)
    assert route["status"] == "ok"
    assert route["planning_only"] is True
    assert route["segments"][1]["link_id"] == key
    assert route["segments"][1]["recheck_before_use"] is True
    assert route["segments"][0]["motion"]["pose"][:2] == [89, 5]
    assert first_leg(route, nav)[1]["setup_id"] == 30142
    revision = route["route_revision"]
    landed = route["segments"][1]["end"]["feet_cm"]
    assert nav.update(revision, start, grounded=False)["status"] == "airborne"
    changes = dict(disabled=[key], via_devices=None, capabilities=[], max_transfers=0)
    preview = nav.prepare_landing(revision, key, landed, **changes)
    assert preview["status"] == "ok" and preview["preview"] is True
    assert preview["motion"]["reused_suffix"] is True
    assert nav.locate(landed)["route_revision"] == revision
    first_leg(preview, nav)
    adopted = nav.update(revision, landed, grounded=True, landing_token=preview["landing_token"], **changes)
    assert adopted["status"] == "ok"
    assert adopted["landing_token"] == preview["landing_token"]
    assert adopted["route_revision"] > revision
    assert first_leg(adopted, nav)[1] is None
    assert nav.update(revision, landed, grounded=True)["status"] == "discard_stale"
    for scope in [dict(max_transfers=0), dict(allowed_links=[])]:
        assert nav.plan(start, goal, via_devices=[key], **scope)["status"] == "conditions_unmet"


def test_same_feet_needs_no_motion_and_invalid_options_are_not_ignored(worker):
    p = [141354.333714, 18957.82866, 31870.257466]
    route = worker.plan(p, p, capabilities=[])
    assert route["status"] == "ok"
    assert route["estimated_seconds"] == 0
    assert first_leg(route, worker)[0].includes_start
    assert worker.plan(p, p, gait="fly")["status"] == "invalid_request"
    assert worker.plan(p, p, motion_candidates=0)["status"] == "invalid_request"
    assert worker.plan(p, p, route_style="short")["route_style"] == "short"


def test_pin_previews_preserve_an_actual_walk_and_motion_cache(worker):
    start = [141354.333714, 18957.82866, 31870.257466]
    dest = [142625, 18755, 31870]
    route = worker.plan(start, dest, camera_yaw=1, capabilities=[])
    assert route["status"] == "ok"
    bounds = worker.arrival_bounds([start, dest], dest, capabilities=[])
    assert bounds["seconds"][0] > 1 and bounds["seconds"][1] == 0
    preview = worker.preview(start, dest, camera_yaw=1, capabilities=[])
    assert preview["preview"] is True and preview["route_revision"] == route["route_revision"]
    assert preview["estimated_seconds"] == pytest.approx(route["estimated_seconds"])
    assert preview["links"] == [] and "segments" not in preview
    assert worker.preview(start, [0, 0, -1000], capabilities=[])["status"] != "ok"
    with patch.object(MotionScorer, "evaluate", side_effect=ValueError("no prediction")):
        assert worker.preview(dest, dest, capabilities=[])["status"] == "model_unavailable"
    assert first_leg(route, worker)[0].includes_start


def test_actor_failure_does_not_desynchronize_navigation_pipe(worker):
    p = [141354.333714, 18957.82866, 31870.257466]
    with patch.object(MotionScorer, "evaluate", side_effect=ValueError("missing PC data")):
        failed = worker.plan(p, p, capabilities=[])
    assert failed["status"] == "model_unavailable"
    assert worker.locate(p)["status"] == "ok"
    assert worker.plan(p, p, capabilities=[])["status"] == "ok"


def test_swept_trace_checks_the_current_revision_without_replanning(worker):
    p = [141354.333714, 18957.82866, 31870.257466]
    target = [142625, 18755, 31870]
    plan = worker.plan(p, target, camera_yaw=1, capabilities=[])
    rev = plan["route_revision"]
    path, _ = first_leg(plan, worker)
    result = MotionScorer(worker.actor).replay(path, [1, 0, 1, 0, 0, "Run"], intervals=(0.042, 0.05, 0.058))
    assert worker.validate_trace(rev, 0, result["trace"])["status"] == "ok"
    assert worker.validate_trace(rev, 0, [*p[:2], p[2] + 1000])["status"] == "blocked"
    assert worker.locate(p)["route_revision"] == rev
    worker.cancel()
    assert worker.validate_trace(rev, 0, result["trace"])["status"] == "discard_stale"
