"""Compare two PC ground planners on identical XYZ requests, with no game access.

    python -m tools.evaluate_silver_planner --output dist/silver_city/pc-plan.json

--cases accepts a JSON list with name, feet_cm, goal_cm and optional camera_yaw,
camera_pitch, character_yaw, options. Special links require the same explicit
options in both arms. The default is a ground-only comparison on local examples.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from math import atan2, degrees
from pathlib import Path
import random
from statistics import median
from time import perf_counter

from plans.silver_city.src.services.device_navigation import first_leg
from plans.silver_city.src.services.navigation_planner import FastestPlanner
from plans.silver_city.src.services.navigation_time import MotionScorer
from plans.silver_city.src.services.route_actor import RouteActor, WEIGHTS


DATA = (
    Path(__file__).resolve().parents[1] / "plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7"
)


def initial(case):
    start, goal = case["feet_cm"], case["goal_cm"]
    default = degrees(atan2(goal[1] - start[1], goal[0] - start[0]))
    yaw = case.get("camera_yaw", default)
    return [yaw, case.get("camera_pitch", 0.0), case.get("character_yaw", yaw), 0.0, 0.0, "Run"]


def after(move):
    axis = (move.get("geometry") or {}).get("exit_xy") or move.get("forward_xy")
    if not axis:
        axis = [a - b for a, b in zip(move["end"]["feet_cm"], move["trigger"]["feet_cm"])]
    yaw = degrees(atan2(axis[1], axis[0]))
    return [yaw, 0.0, yaw, 0.0, 0.0, "Run"]


def simulate(nav, model, case, route, walks, intervals):
    seconds = 0.0
    peak = 0.0
    pose = initial(case)
    for i, (path, device) in enumerate(walks):
        result = model.replay(path, pose, device, intervals=intervals)
        check = nav.validate_trace(route["route_revision"], i, result["trace"])
        if check["status"] != "ok":
            return dict(status=check.get("reason", check["status"]), leg=i, where=check.get("feet_cm"))
        if result["status"] != "reached":
            return dict(status=result["status"], leg=i, error_cm=result.get("end_error_cm"))
        seconds += result["seconds"]
        peak = max(peak, result["peak_cm"])
        if device:
            # A changed approach time can change the remaining cooldown.
            state = (case.get("options", {}).get("link_states") or {}).get(device["link_id"], {})
            seconds = max(seconds, state.get("ready_in_ms", 0) / 1000)
            seconds += device["estimated_seconds"] - device["wait_seconds"]
            pose = after(device)
    return dict(status="ok", seconds=round(seconds, 4), peak_cm=peak)


def evaluate(nav, model, case, style, clocks):
    pose = initial(case)
    options = dict(case.get("options", {"capabilities": []}), route_style=style)
    if style == "fastest":
        options.update(camera_yaw=pose[0], camera_pitch=pose[1], character_yaw=pose[2])
    start = perf_counter()
    route = nav.plan(case["feet_cm"], case["goal_cm"], **options)
    info = dict(status=route["status"], plan_s=round(perf_counter() - start, 5))
    if route["status"] != "ok":
        return dict(info, reason=route.get("reason"))
    legs = []
    segments = route["segments"]
    for off in range(0, len(segments), 2):
        origin = route["start"] if off == 0 else segments[off - 1]["end"]
        try:
            legs.append(first_leg(dict(route, start=origin, segments=segments[off:]), nav))
        except ValueError as exc:
            return dict(info, status="invalid_height_profile", reason=str(exc))
        if off == 0:
            # No charge here for preparing the later exits during an animation.
            info["ready_s"] = round(perf_counter() - start, 5)
    info.update(
        length_m=round(sum(s["length_cm"] for s in segments[::2]) / 100, 3),
        devices=[s["link_id"] for s in segments[1::2]],
        eta_s=route["estimated_seconds"],
        search=route.get("motion"),
        paths=[w["corners_cm"] for w in segments[::2]],
    )
    info["replays"] = [simulate(nav, model, case, route, legs, intervals) for intervals in clocks]
    return info


def summary(tasks, clock):
    failures = {"stable": Counter(), "fastest": Counter()}
    pairs = []
    fixed, lost = [], []
    for trial in tasks:
        current = {}
        for key in failures:
            run = trial[key]
            result = run["replays"][clock] if "replays" in run else run
            if result["status"] != "ok":
                failures[key][result["status"]] += 1
            else:
                current[key] = result["seconds"]
        if len(current) == 2:
            a, b = current["stable"], current["fastest"]
            pairs.append((a, b, a + trial["stable"]["ready_s"], b + trial["fastest"]["ready_s"]))
        elif current:
            (fixed if "fastest" in current else lost).append(trial["name"])
    result = dict(paired=len(pairs), fixed=fixed, lost=lost, failures=failures)
    if pairs:
        a, b, total_a, total_b = map(sum, zip(*pairs))
        result.update(
            faster=sum(x > y for x, y, _, _ in pairs),
            stable_s=round(a, 3),
            fastest_s=round(b, 3),
            saved_s=round(a - b, 3),
            saved_pct=round(100 * (a - b) / a, 2) if a else None,
            including_ready_s=round(total_a - total_b, 3),
            including_ready_pct=round(100 * (total_a - total_b) / total_a, 2) if total_a else None,
        )
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--weights", type=Path, default=WEIGHTS)
    p.add_argument("--cases", type=Path)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--seed", type=int, default=8217)
    p.add_argument("--stress", type=int, default=1)
    args = p.parse_args()
    rng = random.Random(args.seed)
    if args.cases:
        cases = json.loads(args.cases.read_bytes())
    else:
        cases = [
            dict(name=k, **v["request"])
            for k, v in json.loads((args.data / "navigation-examples.json").read_bytes()).items()
        ]
    if not cases or args.stress < 0:
        p.error("Expected cases and a nonnegative stress count.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    actor = RouteActor(args.weights)
    model = MotionScorer(actor)
    tasks = []
    launch = perf_counter()
    with FastestPlanner(args.data, actor=actor) as nav:
        header = dict(
            schema="silver_pc_planner_evaluation.v1",
            actor=actor.name,
            simulator=model.env.version,
            map_version=nav.info["map_version"],
            mesh_revision=nav.info["mesh_revision"],
            worker_startup_s=round(perf_counter() - launch, 4),
            seed=args.seed,
            interpretation="Offline simulation only. Paired times require both arms to settle. "
            "Clock 0 uses the planning clock. Later clocks replay the frozen geometry with timing jitter. "
            "Ready time is planning plus first ground profile on a resident worker.",
        )
        for i, case in enumerate(cases):
            clocks = [(0.05,)] + [
                tuple(rng.choice((0.042, 0.05, 0.05, 0.058)) for _ in range(257)) for _ in range(args.stress)
            ]
            trial = dict(name=case["name"], request=case)
            order = ("stable", "fastest") if i % 2 == 0 else ("fastest", "stable")
            for style in order:
                trial[style] = evaluate(nav, model, case, style, clocks)
            tasks.append(trial)
            print(
                i,
                case["name"],
                *[
                    (
                        s,
                        trial[s]["status"],
                        trial[s]["plan_s"],
                        [r.get("seconds", r["status"]) for r in trial[s].get("replays", [])],
                    )
                    for s in ("stable", "fastest")
                ],
                flush=True,
            )
        stats = [summary(tasks, i) for i in range(args.stress + 1)]
        report = dict(
            header,
            per_clock=stats,
            tasks=tasks,
            median_plan_s={s: median(t[s]["plan_s"] for t in tasks) for s in ("stable", "fastest")},
        )
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(stats))


if __name__ == "__main__":
    main()
