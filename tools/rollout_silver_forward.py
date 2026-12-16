"""Generate PC training trajectories or evaluate a frozen forward actor. No game access."""

from __future__ import annotations
import argparse
import json
import sys
import math
import random
from collections import Counter
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# ruff: noqa: E402
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.motion import GAITS
from plans.silver_city.pc_motion.look import CommandEnv
from plans.silver_city.src.services.forward_actor import ForwardActor, FEATURES
from plans.silver_city.src.services.forward_follower import ForwardFollower
from plans.silver_city.src.services.ground_path import GroundPath, Leg
from tools.silver_forward_teacher import Teacher


def exercises(seed, n):
    """Parametric course families. Never read live acceptance routes for training."""
    rng = random.Random(seed)
    for k in range(n):
        kind = k % 8
        sign = rng.choice([-1, 1])
        length = rng.uniform(1050, 4200)
        if kind in (0, 1, 2):
            v = [(0.0, 0.0)]
            yaw = 0
            for i in range(1 if kind == 0 else 2 if kind == 1 else 4):
                d = rng.uniform(500, 1900) if kind else length
                v.append((v[-1][0] + math.cos(yaw) * d, v[-1][1] + math.sin(yaw) * d))
                yaw += math.radians(rng.uniform(25, 105) * rng.choice((sign, -sign)))
        elif kind in (3, 4, 5):
            npoints = rng.randint(13, 25)
            amp = min(length * (0.37 if kind == 3 else 0.19), rng.uniform(210, 865)) * sign
            v = [
                (i * length / npoints, amp * math.sin(math.pi * i / npoints * (1 if kind == 3 else 2)))
                for i in range(npoints + 1)
            ]
        elif kind == 6:
            x = rng.uniform(980, 1720)
            y = rng.uniform(465, 840) * sign
            step = rng.randint(34, 52)
            v = [
                (x * (1 - math.cos(2 * math.pi * i / step)), y * math.sin(4 * math.pi * i / step))
                for i in range(step + 1)
            ]
        else:
            d = rng.uniform(205, 1100)
            v = [(0.0, 0.0), (d, 0.0)]
        grade = rng.choice((0.0, 0.0, rng.uniform(-0.32, 0.32)))
        pts = [(x, y, grade * x) for x, y in v]
        aim = None
        if kind == 7 or rng.random() < 0.1:
            x, y, z = pts[-1]
            aim = (x + rng.uniform(60, 560), y + rng.uniform(-310, 310), z + rng.uniform(40, 510))
        heading = Leg.between(*pts[:2]).heading
        cam = heading + rng.choice((0.0, rng.uniform(-15, 15), rng.uniform(-165, 165)))
        yield dict(
            id=k,
            kind=kind,
            points=pts[1:],
            start=pts[0],
            camera_yaw=cam,
            character_yaw=cam + rng.uniform(-155, 155),
            camera_pitch=rng.uniform(-27, 16),
            grade=grade,
            aim=aim,
            sprint=bool(rng.random() > 0.21),
            response=rng.choice(("lagged", "lagged", "instant")),
            jitter=rng.choice((0.0, 0.012, 0.027)),
            seed=rng.randrange(10000000),
        )


def play(env, actor, c, *, training=False, save=False, follower=ForwardFollower, displace=None):
    path = GroundPath(c["points"], allow_grade=bool(c.get("grade")), aim_xyz_cm=c.get("aim"))
    f = follower(path, actor=actor, allow_sprint=c.get("sprint", True))
    rng = random.Random(c.get("seed", 0))
    start = c["start"]
    s = env.reset(
        position=start,
        character_yaw=c["character_yaw"],
        camera_yaw=c["camera_yaw"],
        camera_pitch=c["camera_pitch"],
        gait="Run",
    )
    span = c.get("grade", 0.0)
    now = 0.0
    still = 0.3
    active = False
    shift = False
    status = "timeout"
    examples = []
    trace = []
    by_gait = Counter()
    motion_started = False
    interior = 0
    for seq in range(1350):
        g = GAITS[int(s.gait)].lower()
        st = f.history.advance(now, s.camera_yaw, s.character_yaw, (s.vx, s.vy), g, float(active), 0.0, shift)
        yaw = math.radians(s.camera_yaw)
        feet = (s.x, s.y, start[2] + (s.x - start[0]) * span)
        if displace is not None:
            feet = displace(seq, feet)
        f.pitch = s.camera_pitch
        f.camera = (feet[0] - 260 * math.cos(yaw), feet[1] - 260 * math.sin(yaw), feet[2] + 194)
        try:
            cmd = f.decide(st, feet, seq, now, stationary=still > 0.20, can_look=True)
        except TargetRuntimeError as exc:
            status = exc.code
            break
        if training:
            examples.append(f.features)
        if save:
            trace.append(
                [
                    round(now, 2),
                    *feet,
                    s.speed,
                    s.camera_yaw,
                    s.camera_pitch,
                    g,
                    f.index + 1,
                    f.action.gait,
                    f.action.look_yaw,
                    f.action.look_pitch,
                ]
            )
        if cmd is None:
            status = f.finished or "finished"
            break
        assert cmd.forward in (0, 1) and not cmd.right and cmd.jump_id is None
        if not cmd.forward and motion_started and f.release is None:
            interior += 1
        active = cmd.forward > 0
        motion_started |= active
        if not active:
            outcome = "stop"
        elif cmd.sprint:
            outcome = "sprint"
        else:
            outcome = cmd.gait
        shift = cmd.sprint
        by_gait[outcome] += 1
        dt = 0.1 if rng.random() < c.get("jitter", 0) else 0.05
        s = env.drive(outcome, cmd.look_yaw, cmd.look_pitch, dt=dt)
        still = still + dt if s.speed < 2 else 0.0
        now += dt * 1000
    if c.get("aim") is not None and status == "settled":
        status = "aim_failed"
    stats = dict(
        id=c["id"],
        kind=c.get("kind"),
        status=status,
        hit=f.arrived,
        settled=status in ("settled", "aimed"),
        passed=len(f.events),
        expected=1 if getattr(f, "line", None) is not None else len(path.points_cm),
        elapsed_ms=round(now, 3),
        peak=round(f.max_deviation, 3),
        error=round(math.dist(feet[:2], path.points_cm[-1][:2]), 2),
        gait=dict(by_gait),
        idle_before_end=interior,
        release=f.release,
        final=feet,
        yaw=s.camera_yaw,
        pitch=s.camera_pitch,
    )
    if save:
        stats["trace"] = trace
    return stats, np.asarray(examples, dtype=np.float32).reshape(-1, len(FEATURES))


def initialize(weights):
    global envs, model
    model = ForwardActor(weights) if weights else Teacher()
    envs = {name: CommandEnv("Munin", hz=60, control_hz=20, response=name) for name in ("instant", "lagged")}


def rollout(task):
    c, training = task
    return play(envs[c["response"]], model, c, training=training)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory", type=Path)
    ap.add_argument("--weights", type=Path)
    ap.add_argument("--count", type=int, default=512)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--split", choices=("train", "validation", "test"), required=True)
    a = ap.parse_args()
    if not a.weights and a.split == "test":
        ap.error("Supply a frozen model for test")
    a.directory.mkdir(parents=True, exist_ok=False)
    cases = list(exercises(a.seed, a.count))
    stats = []
    examples = []
    with ProcessPoolExecutor(max_workers=a.jobs, initializer=initialize, initargs=(a.weights,)) as pool:
        for i, (one, batch) in enumerate(
            pool.map(rollout, ((c, a.split == "train") for c in cases), chunksize=4)
        ):
            stats.append(one)
            if len(batch):
                examples.append(batch)
            if i % 100 == 99:
                print("routes", i + 1, dict(Counter(v["status"] for v in stats)), flush=True)
    if examples:
        data = np.concatenate(examples, axis=0)
        np.savez(
            a.directory / "examples.npz",
            x=data,
            features=np.asarray(FEATURES),
            seed=a.seed,
            split=a.split,
            source="pc_look",
        )
    result = dict(
        version=CommandEnv.version,
        seed=a.seed,
        split=a.split,
        count=len(stats),
        model=sha256(a.weights.read_bytes()).hexdigest() if a.weights else "teacher",
        hits=sum(v["hit"] for v in stats),
        settled=sum(v["settled"] for v in stats),
        statuses=dict(Counter(v["status"] for v in stats)),
        frames=sum(map(len, examples)),
    )
    print(json.dumps(result), flush=True)
    (a.directory / "report.json").write_text(
        json.dumps(dict(result, cases=stats), allow_nan=False), encoding="utf8"
    )


if __name__ == "__main__":
    main()
