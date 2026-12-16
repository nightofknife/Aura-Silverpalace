"""Generate offline PC policy examples and score disjoint routes against the reconstructed mesh.

No window, bridge or captured client data is used. The simulator predicts body motion,
then Detour checks each resulting physical tick. Samples after contact are discarded.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.aura_base.src.platform.contracts import TargetRuntimeError  # noqa: E402
from plans.silver_city.motion import GAITS  # noqa: E402
from plans.silver_city.src.services.ground_actor import (  # noqa: E402
    FEATURES,
    KEYS,
    GroundActor,
    encode,
)
from plans.silver_city.src.services.ground_path import GroundPath  # noqa: E402
from plans.silver_city.src.services.path_follower import GroundPathFollower  # noqa: E402


def refine(env, obs, cmd):
    """Compare the chosen key and its neighbours over 200 ms, retaining full phase history."""
    if cmd.sprint or cmd.gait != obs.motion.gait or obs.motion.speed < 140:
        return None
    target = obs.target_cm
    f = target[0] - obs.feet_cm[0]
    r = target[1] - obs.feet_cm[1]
    distance = math.hypot(f, r)
    key = KEYS.index((cmd.forward, cmd.right))
    if key == 0 or distance < 115 or distance > 475:
        return None
    heading = math.atan2(r, f) - math.radians(obs.motion.yaw)
    mismatch = math.cos(heading - math.pi * (key - 1) / 4)
    if not 0.55 < mismatch < 0.983:
        return None
    snapshot = env.snapshot()
    values = []
    try:
        for bias in (0, -1, 1):
            candidate = (key - 1 + bias) % 8 + 1
            forward, right = KEYS[candidate]
            yaw = (
                max(-1.0, min(1.0, math.sin(heading - (candidate - 1) * math.pi / 4) * 4.6))
                if bias
                else cmd.look_yaw
            )
            env.restore(snapshot)
            st = env.step(forward, right, camera_dx=3 * yaw, gait=cmd.gait.capitalize(), duration=0.2)
            dx, dy = target[0] - st.x, target[1] - st.y
            progress = (f * st.vx + r * st.vy) / distance
            lateral = abs(f * st.vy - r * st.vx) / distance
            cost = math.hypot(dx, dy) - 0.09 * progress + 0.045 * lateral + abs(bias) * 5.0
            values.append((cost, candidate, yaw))
    finally:
        env.restore(snapshot)
    best = min(values)
    return (best[1], best[2], values[0][0] - best[0])


def init(weights, backend):
    global model, env
    if backend == "markers":
        from plans.silver_city.pc_motion.markers import CommandEnv
    elif backend == "continuity":
        from plans.silver_city.pc_motion.continuity import CommandEnv
    elif backend == "cadence":
        from plans.silver_city.pc_motion.cadence import CommandEnv
    else:
        from plans.silver_city.pc_motion.command import CommandEnv
    model = GroundActor(weights)
    env = CommandEnv("Munin")


def run(c):
    rng = random.Random(43119 + c["id"])
    train = c["split"] == "train"
    yaw = c["yaw"] + rng.choice([0.0, rng.uniform(-22.0, 22.0), rng.uniform(-180.0, 180.0)])
    body = yaw + rng.choice([0, 180, rng.uniform(-180, 180)])
    path = GroundPath(c["points"])
    f = GroundPathFollower(path, policy=model, allow_sprint=rng.random() < 0.48)
    s = env.reset(position=c["start"], character_yaw=body, camera_yaw=yaw)
    fw = right = 0.0
    shift = False
    features = []
    improvements = []
    track = []
    status = "timeout"
    previous = None
    changes = 0
    shifts = 0
    for seq in range(260):
        motion = f.history.advance(
            seq * 50,
            s.camera_yaw,
            s.character_yaw,
            (s.vx, s.vy),
            GAITS[int(s.gait)].lower(),
            fw,
            right,
            shift,
        )
        try:
            cmd = f.decide(motion, tuple(s.position), seq, seq * 50, stationary=s.speed < 1, can_look=True)
        except TargetRuntimeError as e:
            status = e.code
            break
        if cmd is None:
            status = "hit" if f.arrived else "ended"
            break
        if train:
            features.append(encode(f.current))
            if seq % 2 == 0:
                best = refine(env, f.current, cmd)
                if best is not None:
                    improvements.append((seq, *best))
        right, fw = cmd.axes
        if previous is not None and (fw, right) != previous:
            changes += 1
        previous = fw, right
        shift = cmd.sprint
        shifts += shift
        ticks = env.advance(vars(cmd), 0.05, record=True)
        track.extend((round(t.x, 4), round(t.y, 4)) for t in ticks)
        s = ticks[-1]
    stats = dict(
        id=c["id"],
        status=status,
        steps=seq,
        peak_cm=round(f.max_deviation, 2),
        key_changes=changes,
        sprint_requests=shifts,
        model=env.version,
    )
    return stats, track, features, improvements


def sample(source, weights, split, dest, jobs, limit, backend):
    routes = json.loads(source.read_text(encoding="utf8"))
    if routes["map_version"] != "1.0.0.28" or routes["schema"] != "pc_courses.v1":
        raise ValueError("Mismatched simulation courses")
    batch = [c for c in routes["courses"] if c["split"] == split][:limit]
    if not batch:
        raise ValueError("No courses in requested split")
    dest.mkdir(parents=True, exist_ok=True)
    stats = []
    tracks = []
    labels = []
    with ProcessPoolExecutor(max_workers=jobs, initializer=init, initargs=(weights, backend)) as pool:
        for row, track, x, best in pool.map(run, batch, chunksize=12):
            stats.append(row)
            tracks.append(dict(id=row["id"], track=track))
            labels.append((x, best))
            if len(stats) % 500 == 0:
                print(len(stats), len(batch), flush=True)
    if len({v["model"] for v in stats}) != 1:
        raise ValueError("Simulator changed during sampling")
    with TemporaryDirectory(dir=dest) as tmp:
        path = Path(tmp)
        inp, out = path / "tracks.json", path / "verified.json"
        inp.write_text(
            json.dumps(
                dict(mesh_revision=routes["mesh_revision"], tracks=tracks),
                separators=(",", ":"),
                allow_nan=False,
            ),
            encoding="utf8",
        )
        subprocess.run(
            [
                "node",
                str(Path(__file__).with_name("sample_silver_routes.mjs")),
                "verify",
                str(source),
                str(inp),
                str(out),
            ],
            check=True,
        )
        checks = json.loads(out.read_text(encoding="utf8"))
    if len(checks["results"]) != len(stats) or checks["mesh_revision"] != routes["mesh_revision"]:
        raise ValueError("Missing verification of physical ticks")
    rows = []
    refinements = []
    keys = []
    for row, check, (x, best) in zip(stats, checks["results"], labels):
        if check["id"] != row["id"]:
            raise ValueError("Mismatched track")
        row["surface_error"] = check["error"]
        row["valid_ticks"] = check["tick"]
        if split == "train":
            # The alternative actions cover four decisions. Stay away from the
            # first surface contact and from the open end of a recording.
            n = max(0, min(check["tick"] // 3, len(x)) - 3)
            refinements.extend((len(rows) + i, k, yaw, gain) for i, k, yaw, gain in best if i < n)
            rows.extend(x[:n])
            keys.extend([row["id"]] * n)
    passed = [r for r in stats if r["status"] == "hit" and not r["surface_error"]]
    summary = dict(
        simulation_only=True,
        split=split,
        simulator=stats[0]["model"],
        character_proxy="Munin",
        actor_sha256=sha256(weights.read_bytes()).hexdigest(),
        map_version=routes["map_version"],
        mesh_revision=routes["mesh_revision"],
        courses=len(stats),
        success=len(passed),
        statuses=dict(Counter(v["status"] for v in stats)),
        surface_rejected=sum(bool(r["surface_error"]) for r in stats),
        physical_ticks=sum(r["valid_ticks"] for r in stats),
        training_rows=len(rows),
        compared=len(refinements),
        improved=sum(gain > 1.0 for i, k, yaw, gain in refinements),
    )
    if passed:
        summary.update(
            median_ms=float(np.median([q["steps"] * 50 for q in passed])),
            peak_p95_cm=round(float(np.percentile([q["peak_cm"] for q in passed], 95)), 2),
        )
    if split == "train":
        np.savez_compressed(
            dest / "examples.npz",
            features=FEATURES,
            x=np.asarray(rows, dtype="f"),
            course_ids=np.asarray(keys, dtype=np.int32),
            refinements=np.asarray(refinements).reshape(-1, 4),
            split=split,
            source="pc_simulation",
            simulator=stats[0]["model"],
            mesh_revision=routes["mesh_revision"],
        )
    print(json.dumps(summary))
    (dest / "report.json").write_text(
        json.dumps(dict(**summary, results=stats), ensure_ascii=False), encoding="utf8"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("courses", type=Path)
    p.add_argument("weights", type=Path)
    p.add_argument("split", choices=["train", "evaluation"])
    p.add_argument("dest", type=Path)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--limit", type=int)
    p.add_argument("--backend", choices=["command", "cadence", "continuity", "markers"], default="cadence")
    a = p.parse_args()
    sample(a.courses, a.weights, a.split, a.dest, a.jobs, a.limit, a.backend)
