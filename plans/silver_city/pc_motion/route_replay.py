"""Offline replay of complete flat drive bouts. Only the first pose seeds XY/velocity.

For both models the previous *observed* camera heading and gait are exogenous
inputs. This tests locomotion given a camera and gait trace, not their inference
or autonomous steering. The output contains relative coordinates only.
"""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median

from .posture import PostureEnv, default_table, rotate
from .validate_posture import ROOT, DIST, grounded, logs, delta


def replay(data, models):
    frames = [
        r for r in data if r["kind"] == "frame" and r["phase"] in ("active", "coast")
    ]
    # Duplicate samples are not additional physics ticks. Reject any other lost ground/control.
    usable = [r for r in frames if not r["state"]["sample"].get("duplicate")]
    if not usable or not all(grounded(r) for r in usable):
        return "invalid_sample"
    initial = usable[0]["state"]
    p = initial["pose"]
    if (
        not initial["stationary"]
        or initial["command"]["direction_active"]
        or not usable[-1]["state"]["stationary"]
    ):
        return "missing_rest"
    if not any(r["state"]["command"]["direction_active"] for r in usable):
        return "no_input"
    xyz = p["feet_xyz_cm"]
    if any(abs(r["state"]["pose"]["feet_xyz_cm"][2] - xyz[2]) > 15 for r in usable):
        return "not_level"
    if any(
        r["state"]["support"]["gait"] not in ("walk", "run", "sprint") for r in usable
    ):
        return "unknown_gait"
    for env in models:
        env.reset(
            character_yaw=delta(p["character_yaw"] - p["yaw"]),
            gait=initial["support"]["gait"].title(),
        )
    start = initial["sample"]["ms"]
    points = [[0, 0, 0, 0, 0, 0, 0]]
    variants = set()
    for before, after in zip(usable, usable[1:]):
        a, b = before["state"], after["state"]
        dt = (b["sample"]["ms"] - a["sample"]["ms"]) / 1000
        if not 0 < dt <= 0.15:
            return "gap"
        c = b["command"]
        f, r = rotate(c["forward"], c["right"], a["pose"]["yaw"] - p["yaw"])
        scale = max(1, math.hypot(f, r))
        if c["direction_active"]:
            transport = "axis" if (after.get("held") or {}).get("analog") else "keys"
            models[1].transport = transport
            variants.add(transport)
        x, y, _ = b["pose"]["feet_xyz_cm"]
        mx, my = rotate(x - xyz[0], y - xyz[1], -p["yaw"])
        row = [(b["sample"]["ms"] - start) / 1000, mx, my]
        for env in models:
            nearest = round(dt * env.hz) / env.hz
            seconds = nearest if nearest > 0 and abs(nearest - dt) <= 1.001e-6 else dt
            s = env.step(
                f / scale,
                r / scale,
                gait=a["support"]["gait"].title(),
                duration=seconds,
            )
            row.extend([s.x, s.y])
        points.append([round(v, 4) for v in row])
    item = dict(
        episode=data[0]["episode"],
        seconds=points[-1][0],
        inputs=sorted(variants),
        distance_cm=round(
            sum(math.dist(a[1:3], b[1:3]) for a, b in zip(points, points[1:])), 2
        ),
        points=points,
    )
    for index, name in ((3, "base"), (5, "posture")):
        errors = [math.dist(q[1:3], q[index : index + 2]) for q in points]
        # Same recorded end instant. Do not wait extra for the simulated actor to stop.
        item[name] = dict(
            end_cm=round(errors[-1], 3),
            peak_cm=round(max(errors), 3),
            median_cm=round(median(errors), 3),
        )
    return item


def evaluate(manifest, destination):
    t = default_table()
    models = (
        t.reference.env("Munin", assist=False),
        PostureEnv("Munin", table=t, assist=False),
    )
    skipped = Counter()
    results = []
    for _, _, raw in logs(
        DIST / "motion-timing/profile-v1.json",
        manifest,
        ROOT / "logs/silver_city/drive",
        ["evening"],
    ):
        result = replay([json.loads(s) for s in raw.splitlines()], models)
        if isinstance(result, str):
            skipped[result] += 1
        else:
            results.append(result)
    if not results:
        raise ValueError(f"No usable trajectories: {skipped}")
    summary = {
        "segments": len(results),
        "excluded": skipped,
        "improved": sum(r["posture"]["end_cm"] < r["base"]["end_cm"] for r in results),
    }
    for name in ("base", "posture"):
        values = sorted(r[name]["end_cm"] for r in results)
        summary[name] = dict(
            median_cm=round(median(values), 3),
            p95_cm=values[math.ceil(len(values) * 0.95) - 1],
        )
    print(json.dumps(summary))
    destination.write_text(
        json.dumps(dict(summary=summary, series=results), allow_nan=False),
        encoding="utf8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    evaluate(args.manifest, args.destination)
