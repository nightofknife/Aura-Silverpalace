"""A deterministic observation-only point follower to sanity-check the Gym task."""

import json
import math
from pathlib import Path
from statistics import mean

from ._native import ROOT
from .catalog import get_catalog
from .reach import FlatReachEnv


def evaluate(seeds=16):
    if seeds < 1:
        raise ValueError("seeds must be positive")
    report = {
        "controller": "Normalized goal direction, reduced stick near target",
        "goal_radius_cm": 45,
        "seeds": seeds,
        "episodes": 0,
        "success": 0,
        "roles": {},
    }
    for pid, name in get_catalog().names.items():
        task = FlatReachEnv(pid, horizon=150, radius=report["goal_radius_cm"])
        steps, distances = [], []
        for seed in range(seeds):
            obs, info = task.reset(seed=seed)
            while True:
                f, r = map(float, obs[:2])
                norm = math.hypot(f, r)
                scale = min(9.0, 1.0 / max(norm, 1e-9))
                obs, _, done, timeout, info = task.step([f * scale, r * scale, 0.0, 0.0])
                if done or timeout:
                    break
            steps.append(task.steps)
            distances.append(info["distance_cm"])
        task.close()
        wins = sum(d <= task.radius for d in distances)
        report["roles"][name] = {
            "success": wins,
            "mean_steps": mean(steps),
            "max_steps": max(steps),
            "mean_final_cm": mean(distances),
        }
        report["episodes"] += seeds
        report["success"] += wins
    return report


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=ROOT / "dist/silver_city/motion-v0.1/baseline.json")
    p.add_argument("--seeds", type=int, default=16)
    args = p.parse_args()
    result = evaluate(args.seeds)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf8")
    print(result["success"], "/", result["episodes"], "goals reached")
