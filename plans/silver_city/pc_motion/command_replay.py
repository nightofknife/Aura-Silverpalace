"""Reproduce decision-only PC playback, retaining intermediate trajectory errors.

Never scan the drive directory. Read only explicitly listed complete records
and compare their digests. Feed no observed state after the initial reset.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from .command import CommandEnv
from .posture import PostureEnv, default_table, rotate
from .validate_posture import ROOT, read, delta


def measure(env, frames, commands):
    first = frames[0]["state"]
    pose = first["pose"]
    x, y, _ = pose["feet_xyz_cm"]
    env.reset(
        position=pose["feet_xyz_cm"],
        velocity=first["velocity"]["xyz_cm_s"][:2],
        camera_yaw=pose["yaw"],
        camera_pitch=pose["pitch"],
        character_yaw=pose["character_yaw"],
        gait=first["support"]["gait"].title(),
    )
    result = [[0, 0]]
    valid_errors = []
    for prev, current in zip(frames, frames[1:]):
        sample = prev["state"]["sample"]
        actual = current["state"]
        cmd = commands[sample["seq"]]
        dt = (actual["sample"]["ms"] - sample["ms"]) / 1000
        if (
            not 0 < dt <= 0.150001
            or cmd.get("jump_id") is not None
            or cmd.get("look_pitch")
        ):
            raise ValueError("Broken cadence, jump or unsupported camera axis")
        if isinstance(env, CommandEnv):
            s = env.advance(cmd, dt)
        else:
            gait = "Sprint" if cmd["sprint"] else cmd["gait"].title()
            tick = round(dt * env.hz) / env.hz
            if tick and abs(dt - tick) < 1.01e-6:
                dt = tick
            s = env.step(
                cmd["forward"],
                cmd["right"],
                camera_dx=0.75 * cmd["look_yaw"],
                gait=gait,
                duration=dt,
            )
        result.append(rotate(s.x - x, s.y - y, -pose["yaw"]))
        if current["usable"]:
            valid_errors.append(
                math.dist(s.position[:2], actual["pose"]["feet_xyz_cm"][:2])
            )
    return dict(
        end_cm=round(valid_errors[-1], 3),
        peak_cm=round(max(valid_errors), 3),
        yaw_error=round(
            abs(delta(s.character_yaw - actual["pose"]["character_yaw"])), 3
        ),
        camera_error=round(abs(delta(s.camera_yaw - actual["pose"]["yaw"])), 3),
    ), result


def summarize(values):
    ordered = sorted(values)
    return dict(
        median=round(median(values), 3),
        p95=ordered[math.ceil(len(values) * 0.95) - 1],
        maximum=ordered[-1],
    )


def report(index, drive, output):
    envs = {
        "base": default_table().reference.env("Munin"),
        "posture": PostureEnv(),
        "command": CommandEnv(),
    }
    items = []
    seen = set()
    for scene in read(index):
        if not scene.get("completed", True):
            continue
        eid = scene["episode"]
        if (
            eid in seen
            or len(eid) != 32
            or any(c not in "0123456789abcdef" for c in eid)
        ):
            raise ValueError("Duplicate or invalid record ID")
        seen.add(eid)
        data = (drive / (eid + ".jsonl")).read_bytes()
        if hashlib.sha256(data).hexdigest() != scene["sha256"]:
            raise ValueError("Recording changed")
        rows = list(map(json.loads, data.splitlines()))
        if (
            rows[0]["episode"] != eid
            or rows[0]["hz"] != 20
            or not rows[-1]["completed"]
        ):
            raise ValueError("Expected a completed 20 Hz run")
        frames = [
            f
            for f in rows
            if f["kind"] == "frame"
            and f["phase"] == "active"
            and not f["state"]["sample"].get("duplicate")
        ]
        if len(frames) < 2 or not frames[0]["usable"] or not frames[-1]["usable"]:
            raise ValueError("Need valid endpoint poses")
        commands = {
            r["based_on"]: r["command"]
            for r in rows
            if r["kind"] == "decision" and r["status"] == "accepted"
        }
        origin = frames[0]["state"]
        x, y, _ = origin["pose"]["feet_xyz_cm"]
        pts = []
        for f in frames:
            s = f["state"]
            a, b, _ = s["pose"]["feet_xyz_cm"]
            t = (s["sample"]["ms"] - origin["sample"]["ms"]) / 1000
            pts.append([t, *rotate(a - x, b - y, -origin["pose"]["yaw"])])
        result = dict(
            episode=eid,
            case=scene["group"] + "/" + scene["case"],
            seconds=pts[-1][0],
            points=pts,
        )
        for key, env in envs.items():
            result[key], predicted = measure(env, frames, commands)
            for p, q in zip(pts, predicted, strict=True):
                p.extend(q)
        result["points"] = [[round(x, 4) for x in p] for p in pts]
        result["valid"] = [bool(f["usable"]) for f in frames]
        items.append(result)
    if not items:
        raise ValueError("No usable scenarios")
    summary = {
        k: {
            label: summarize([r[k][label] for r in items])
            for label in ("end_cm", "peak_cm", "yaw_error", "camera_error")
        }
        for k in envs
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            dict(
                model=CommandEnv.version,
                index_sha256=hashlib.sha256(index.read_bytes()).hexdigest(),
                summary=summary,
                series=items,
            ),
            allow_nan=False,
            ensure_ascii=False,
        ),
        encoding="utf8",
    )
    for k in envs:
        print(k, summary[k]["end_cm"], summary[k]["peak_cm"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("index", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--drive", type=Path, default=ROOT / "logs/silver_city/drive")
    args = p.parse_args()
    report(args.index, args.drive, args.output)
