"""PC line tracking checks using only the frozen simulator and local relative routes."""

from __future__ import annotations

import argparse
import itertools
import json
import math
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# ruff: noqa: E402
from plans.silver_city.pc_motion.look import CommandEnv, MODEL_VERSION
from plans.silver_city.src.services.drive_look import model_calibration
from plans.silver_city.src.services.ground_path import GroundPath, geometry
from plans.silver_city.src.services.route_actor import RouteActor, WEIGHTS
from plans.silver_city.src.services.route_follower import RouteFollower
from tools.collect_silver_route import scenarios
from tools.rollout_silver_forward import play

COURSES = ROOT / "docs/research/pc-route-courses.json"


class ShiftDelay(CommandEnv):
    """Stress assumption only. Some live sessions stay in sprint after Shift up.

    Hold sprint until two walk requests. Model the PC driver's explicit mode
    change after a sustained run request. No changes to the frozen simulator.
    """

    def reset(self, *args, **kwargs):
        self.latched = self.was_walk = False
        self.held_s = self.run_s = 0.0
        return super().reset(*args, **kwargs)

    def drive(self, gait, look_yaw, look_pitch, dt):
        if gait == "run" and self.latched:
            if self.run_s >= 0.235:
                gait = "walk"
            self.run_s += dt
        else:
            self.run_s = 0.0
        if gait == "sprint":
            self.held_s += dt
            if self.held_s >= self.hold_s:
                self.latched = True
        if gait == "stop" or (self.was_walk and gait == "walk"):
            self.latched = False
        self.was_walk = gait == "walk" and self.latched
        if self.latched:
            gait = "sprint"
        if gait != "sprint":
            self.held_s = 0.0
        return super().drive(gait, look_yaw, look_pitch, dt)


def plaza(seed):
    courses = json.loads(COURSES.read_bytes())
    # Per-decision probability of an extra frame and simulated latch time.
    delays = [
        (0.0, 0.0),
        (0.018, 1.1),
        (0.025, 1.1),
        (0.043, 1.1),
        (0.065, 1.1),
        (0.05, 0.0),
        (0.026, 0.0),
        (0.07, 0.01),
        (0.038, 0.01),
        (0.0, 0.01),
    ]
    for j, (jitter, hold) in enumerate(delays):
        for i, (name, points) in enumerate(courses.items()):
            n = seed + j * 1200 + i * 153
            rng = random.Random(n)
            angle = rng.uniform(-math.pi, math.pi)
            delta = rng.uniform(0.0, 38.0) if j else 0.0
            yield dict(
                id=f"{name}#{j}",
                start=(math.cos(angle) * delta, math.sin(angle) * delta, 0.0),
                points=points,
                camera_yaw=rng.uniform(-180, 180),
                character_yaw=rng.uniform(-180, 180),
                camera_pitch=rng.uniform(-25, 9),
                response="lagged",
                jitter=jitter,
                sticky=hold,
                seed=n,
            )


def recovery():
    curve = [
        (3000 + 1300 * math.sin(t), 1300 * (1.0 - math.cos(t)), 0.0) for t in np.linspace(0, math.pi / 2, 14)
    ]
    tracks = {
        "straight": (1500, [(4700.0, 0.0, 0.0)]),
        "curve": (3200, curve + [(4300, 2700, 0.0), (4300, 3800, 0.0)]),
        "subdivided": (1380, [(1750, 0.0, 0.0), (3200, 0.0, 0.0), (4400, 0.0, 0.0)]),
        "zig": (1380, [(1900, 0.0, 0.0), (2800, 900.0, 0.0), (4200, 900.0, 0.0)]),
    }
    for name, (start, points) in tracks.items():
        for delta, sign, ramp, correct in itertools.product(
            (24, 50, 80, 130, 185), (-1, 1), (1, 5), (False, True)
        ):
            yield dict(
                id=f"{name}/{sign * delta}/{ramp}/{int(correct)}",
                kind=name,
                start=(0.0, 0.0, 0.0),
                points=points,
                camera_yaw=0.0,
                character_yaw=0.0,
                camera_pitch=-11.0,
                response="lagged",
                push_cm=delta * sign,
                at_x=start,
                ramp=ramp,
                correct=correct,
            )


def evaluate(env, actor, case):
    start = None

    def displace(i, feet):
        # A persistent world offset applied over one or five ticks. The
        # simulator continues from its exact prior speed and gait phase.
        nonlocal start
        if start is None and feet[0] >= case["at_x"]:
            start = i
        if start is None:
            return feet
        y = feet[1] + case["push_cm"] * min(1.0, (i - start + 1) / case["ramp"])
        return feet[0], y, feet[2]

    def follower(*args, **kwargs):
        f = RouteFollower(*args, **kwargs)
        f.window.correct = case.get("correct", True)
        return f

    result, _ = play(
        env, actor, case, save=True, follower=follower, displace=displace if "push_cm" in case else None
    )
    frames = result["trace"]
    nonzero = [i for i, row in enumerate(frames) if row[9] != "stop"]
    moving = frames[nonzero[0] : nonzero[-1] + 1] if nonzero else []
    runs = [sum(1 for _ in group) for _, group in itertools.groupby(moving, key=lambda row: row[9])]
    m = dict(
        id=case["id"],
        status=result["status"],
        arrived=result["hit"],
        settled=result["settled"],
        events=result["passed"],
        peak_cm=result["peak"],
        end_cm=result["error"],
        direction_ms=(moving[-1][0] - moving[0][0] + 50) if moving else 0,
        gaits=dict(Counter(row[7] for row in moving)),
        short_requests=sum(k <= 3 for k in runs[1:-1]),
    )
    if "push_cm" in case:
        legs, _ = geometry(GroundPath(case["points"]), case["start"])
        # Geometric distance is an offline diagnostic, never a progress jump.
        recovery_ms = None
        if start is not None:
            for row in frames[start + case["ramp"] :]:
                if min(leg.project(row[1:4])[-1] for leg in legs) < 12:
                    recovery_ms = row[0] - frames[start][0]
                    break
        m.update(
            shape=case["kind"], smooth=case["correct"], recovery_ms=recovery_ms, displaced=start is not None
        )
    return m


def summary(rows):
    gaits = sum((Counter(r["gaits"]) for r in rows), Counter())
    times = [r["recovery_ms"] for r in rows if r.get("recovery_ms") is not None]
    return dict(
        count=len(rows),
        arrived=sum(r["arrived"] for r in rows),
        settled=sum(r["settled"] for r in rows),
        outcomes=dict(Counter(r["status"] for r in rows)),
        seconds=sum(r["direction_ms"] for r in rows) / 1000,
        peak_cm=max(r["peak_cm"] for r in rows),
        p95_of_peaks_cm=round(float(np.percentile([r["peak_cm"] for r in rows], 95)), 2),
        short_requests=sum(r["short_requests"] for r in rows),
        frames_by_gait=dict(gaits),
        recovered=len(times) if "displaced" in rows[0] else None,
        median_recovery_ms=statistics.median(times) if times else None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--weights", type=Path, default=WEIGHTS)
    parser.add_argument("--suite", choices=("plaza", "random", "recovery"), required=True)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--count", type=int, default=256)
    args = parser.parse_args()
    if args.output.exists() or args.count < 1:
        parser.error("Use a new output path and a positive case count")
    if args.suite == "recovery":
        cases = recovery()
    elif args.suite == "plaza":
        cases = plaza(args.seed if args.seed is not None else 217141)
    else:
        source = scenarios(args.seed if args.seed is not None else 742065, args.count, long_arcs=True)
        cases = (dict(c, sticky=1.1, jitter=0.03 if c["id"] % 2 else 0.0) for c in source)
    envs = {}
    actor = RouteActor(args.weights)
    results = []
    for case in cases:
        key = case["response"], case.get("sticky", 0.0)
        if key not in envs:
            envs[key] = (ShiftDelay if key[1] else CommandEnv)(response=key[0])
            envs[key].hold_s = key[1]
        results.append(evaluate(envs[key], actor, case))
    if args.suite == "recovery":
        stats = {str(value): summary([r for r in results if r["smooth"] == value]) for value in [False, True]}
    else:
        stats = summary(results)
    report = dict(
        actor=actor.name,
        horizon_m=actor.horizon_m,
        simulator=MODEL_VERSION,
        trained_camera=model_calibration(actor.look_profile),
        simulated_camera=model_calibration(),
        suite=args.suite,
        stats=stats,
        results=results,
    )
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf8") as fd:
        json.dump(report, fd, indent=2)
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
