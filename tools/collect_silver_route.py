"""Offline demonstrations. Student inputs contain only ordered camera-local XYZ points."""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# ruff: noqa: E402
from plans.silver_city.src.services.drive_look import model_calibration
from plans.silver_city.src.services.forward_actor import GAITS
from plans.silver_city.src.services.ground_path import GroundPath, geometry
from plans.silver_city.src.services.route_window import WINDOWS_CM, RouteWindow
from tools.rollout_silver_forward import CommandEnv, exercises, play
from tools.silver_forward_teacher import Teacher


def scenarios(seed, count, *, long_arcs=False):
    rng = random.Random(seed * 19 + 13)
    for item in exercises(seed, count):
        item["sprint"] = True
        item["aim"] = None
        if long_arcs and item["id"] % 4 != 0:
            # Longer arc, slalom, switchbacks and a mix of short and long approaches.
            sign = rng.choice((1, -1))
            grade = item["grade"]
            cur = [(0.0, 0.0, 0.0)]
            if item["id"] % 4 in (1, 2):
                length = rng.uniform(2100, 7400)
                angle = math.radians(rng.uniform(14, 55))
                direction = sign * rng.choice([1, 2, 3])
                n = rng.randint(12, 36)
                step = length / n
                for i in range(n):
                    x, y, _ = cur[-1]
                    a = angle * math.sin((i + 0.5) * direction * math.pi / n)
                    x += step * math.cos(a)
                    cur.append((x, y + step * math.sin(a), grade * x))
            else:
                a = 0.0
                for j in range(rng.randrange(2, 6)):
                    x, y, _ = cur[-1]
                    d = rng.uniform(580, 2900 if j == 0 else 1750)
                    x += d * math.cos(a)
                    cur.append((x, y + d * math.sin(a), grade * x))
                    a += math.radians(rng.uniform(30, 100)) * rng.choice((-1, 1))
            item.update(points=cur[1:], camera_yaw=rng.uniform(-175, 175))
        yield item


def initialize():
    global envs, teacher
    teacher = Teacher()
    envs = {resp: CommandEnv(response=resp) for resp in ("instant", "lagged")}


def sample_row(c):
    sim = envs[c["response"]]
    r, _ = play(sim, teacher, c, save=True)
    legs, _ = geometry(GroundPath(c["points"], allow_grade=bool(c["grade"])), c["start"])
    windows = [RouteWindow(h) for h in WINDOWS_CM]
    samples, actions = [], []
    stop_at = r["release"]["ms"] if r["release"] else math.inf
    for t, x, y, z, speed, yaw, pitch, _, gate, gait, dy, dp in r["trace"]:
        if t > stop_at + 200:
            break
        obs = SimpleNamespace(feet_cm=(x, y, z), motion=SimpleNamespace(yaw=yaw), waypoint=gate)
        samples.append([w.sample(obs, legs, pitch) for w in windows])
        actions.append(
            [GAITS.index(gait) if t < stop_at else 0, dy if t < stop_at else 0.0, dp if t < stop_at else 0.0]
        )
    return r["status"], np.asarray(samples, dtype=np.float32), np.asarray(actions, dtype=np.float32)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--count", type=int, default=1400)
    cli.add_argument("--seed", type=int, required=True)
    cli.add_argument("--jobs", type=int, default=5)
    cli.add_argument("--long-arcs", action="store_true")
    a = cli.parse_args()
    a.folder.mkdir(parents=True, exist_ok=False)
    obs, actions, sizes = [], [], []
    statuses = Counter()
    with ProcessPoolExecutor(max_workers=a.jobs, initializer=initialize) as pool:
        for i, (status, x, y) in enumerate(
            pool.map(sample_row, scenarios(a.seed, a.count, long_arcs=a.long_arcs), chunksize=5)
        ):
            statuses[status] += 1
            if status == "settled" and len(x):
                obs.append(x)
                actions.append(y)
                sizes.append(len(x))
            if (i + 1) % 200 == 0:
                print(i + 1, dict(statuses), sum(sizes), flush=True)
    table = dict(
        seed=a.seed,
        split="train",
        source="pc_forward_xyz",
        version=CommandEnv.version,
        count=a.count,
        retained=len(sizes),
        decisions=sum(sizes),
        statuses=statuses,
        horizons_m=list(WINDOWS_CM),
        long_arcs=a.long_arcs,
        **model_calibration(),
    )
    np.savez(
        a.folder / "examples.npz",
        xyz=np.concatenate(obs),
        labels=np.concatenate(actions),
        lengths=np.array(sizes),
        horizons=np.array(list(WINDOWS_CM)),
        seed=a.seed,
        split="train",
        source=table["source"],
        **model_calibration(),
    )
    (a.folder / "report.json").write_text(json.dumps(table, indent=2), encoding="utf8")
    print(json.dumps(table), flush=True)


if __name__ == "__main__":
    main()
