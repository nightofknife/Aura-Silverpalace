"""Paired comparisons on held-out Silver drive logs. No game or training imports.

The command in frame n describes the controls observed before that read. Its
actual application tick is unknown. Compare both models at the same monotonic
sample times, with the pose seeded only once at the beginning of each event.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median
from zipfile import ZipFile

from .posture import PostureEnv, default_table

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "dist/silver_city"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def logs(timing, evening, drive, splits):
    data = read(timing)
    archive = timing.parent / data["meta"]["package"]
    if digest(archive.read_bytes()) != data["meta"]["sha256"]:
        raise ValueError("Archive fingerprint changed")
    seen = set()
    with ZipFile(archive) as z:
        for rec in data["episodes"]:
            eid = rec["episode"]
            if eid in seen:
                raise ValueError("Repeated episode")
            seen.add(eid)
            part = rec["partition"]
            if part not in splits or not rec["completed"] or rec["excluded_reason"]:
                continue
            raw = z.read(rec["path"])
            if digest(raw) != rec["sha256"]:
                raise ValueError("Recording fingerprint changed")
            yield part, eid, raw
    if "evening" in splits:
        for rec in read(evening):
            eid = rec["episode"]
            if (
                eid in seen
                or len(eid) != 32
                or not all(c in "0123456789abcdef" for c in eid)
            ):
                raise ValueError("Duplicate or invalid episode")
            seen.add(eid)
            if rec["completed"]:
                raw = (drive / (eid + ".jsonl")).read_bytes()
                if digest(raw) != rec["sha256"]:
                    raise ValueError("Evening recording changed")
                yield "evening", eid, raw


def angle(s):
    cmd = s["command"]
    return math.degrees(math.atan2(cmd["right"], cmd["forward"]))


def delta(deg):
    return (deg + 180) % 360 - 180


def grounded(frame):
    s = frame["state"]
    p = s.get("support") or {}
    return (
        frame.get("usable")
        and not frame.get("overlaps_input")
        and not s["sample"]["reset"]
        and not s["sample"].get("duplicate")
        and s["quality"] == "ready"
        and p.get("mode") == "walking"
        and p.get("grounded") is True
        and (s.get("world") or {}).get("map_id") == "SP_OW_Main"
        and (s.get("velocity") or {}).get("source") == "game"
        and not s["command"]["jump_requested"]
    )


def events(frames, rejected):
    """Stable non-camera inputs only. Reject gaps, mixed controls and slope."""
    states = [f["state"] for f in frames]
    ok = [grounded(f) for f in frames]
    held = [s["command"]["direction_active"] for s in states]
    ts = [s["sample"]["ms"] for s in states]
    age = 0.0
    for i, (a, b) in enumerate(zip(states, states[1:])):
        if not ok[i] or (a["support"] or {}).get("gait") not in (
            "walk",
            "run",
            "sprint",
        ):
            age = 0.0
            continue
        if i and ok[i - 1] and held[i] and held[i - 1] and ts[i] - ts[i - 1] <= 150:
            age += (ts[i] - ts[i - 1]) / 1000
        else:
            age = 0.0
        d = abs(delta(angle(b) - angle(a)))
        speed = a["velocity"]["xy_cm_s"]
        if not held[i] and held[i + 1] and speed <= 3:
            kind = "start"
        elif held[i] and not held[i + 1] and speed >= 3:
            kind = "stop"
        elif held[i] and held[i + 1] and speed >= 80 and d >= 30:
            kind = "pivot" if d >= 120 else "turn"
        else:
            continue
        gait = a["support"]["gait"]
        targets = {}
        for j in range(i + 1, len(states)):
            s = states[j]
            ms = ts[j] - ts[i]
            if not ok[j] or not 0 < ts[j] - ts[j - 1] <= 150 or ms > 3500:
                break
            if abs(s["pose"]["feet_xyz_cm"][2] - a["pose"]["feet_xyz_cm"][2]) > 15:
                break
            h = frames[j].get("held") or {}
            if h.get("look_yaw") or h.get("look_pitch"):
                break
            if kind == "stop":
                if held[j]:
                    break
                if s["stationary"] and ms >= 200:
                    targets["settled"] = j
                    break
            else:
                if (
                    not held[j]
                    or s["support"]["gait"] != gait
                    or ms > 530
                    or abs(delta(angle(s) - angle(b))) > 8
                    or s["command"]["sprint_requested"]
                    != b["command"]["sprint_requested"]
                ):
                    break
                for target in (200, 500):
                    if abs(ms - target) <= 30 and (
                        target not in targets
                        or abs(ms - target) < abs(ts[targets[target]] - ts[i] - target)
                    ):
                        targets[target] = j
        if not targets:
            rejected[kind] += 1
        for horizon, j in targets.items():
            yield kind, horizon, age, states[i : j + 1]


def steering(frames):
    """Moving-camera turns. Supply the heading measured *before* each interval.

    Do not infer camera commands or reset the predicted position/body. The
    result measures conditional planar response only, not camera accuracy.
    """
    skip_until = -1
    for i, f in enumerate(frames[:-1]):
        a, b = f["state"], frames[i + 1]["state"]
        start = a["sample"]["ms"]
        if (
            start < skip_until
            or not grounded(f)
            or a["velocity"]["xy_cm_s"] < 80
            or not a["command"]["direction_active"]
            or not b["command"]["direction_active"]
        ):
            continue
        d = abs(delta(angle(b) - angle(a)))
        if d < 30:
            continue
        seq = [a]
        candidates = []
        has_look = False
        for row in frames[i + 1 :]:
            s = row["state"]
            dt = s["sample"]["ms"] - seq[-1]["sample"]["ms"]
            ms = s["sample"]["ms"] - start
            if (
                not 0 < dt <= 150
                or ms > 230
                or not grounded(row)
                or abs(s["pose"]["feet_xyz_cm"][2] - a["pose"]["feet_xyz_cm"][2]) > 15
                or a["support"]["gait"] not in ("walk", "run", "sprint")
                or s["support"]["gait"] != a["support"]["gait"]
                or not s["command"]["direction_active"]
            ):
                break
            before = seq[-1]["pose"]["yaw"]
            # The first camera frame is our fixed XY basis for both models.
            heading = math.radians(delta(before - a["pose"]["yaw"]))
            c, sn = math.cos(heading), math.sin(heading)
            v, w = s["command"]["forward"], s["command"]["right"]
            gain = max(1.0, math.hypot(v, w))
            command = dict(
                s["command"],
                forward=(c * v - sn * w) / gain,
                right=(sn * v + c * w) / gain,
            )
            seq.append(dict(s, command=command))
            has_look |= bool((row.get("held") or {}).get("look_yaw"))
            if ms >= 170 and has_look:
                candidates.append((abs(ms - 200), len(seq)))
        if candidates:
            j = min(candidates)[1]
            skip_until = seq[j - 1]["sample"]["ms"]
            k = i
            while k > 0 and grounded(frames[k - 1]):
                prior = frames[k - 1]["state"]
                if (
                    not prior["command"]["direction_active"]
                    or prior["support"]["gait"] != a["support"]["gait"]
                    or not 0
                    < frames[k]["state"]["sample"]["ms"] - prior["sample"]["ms"]
                    <= 150
                ):
                    break
                k -= 1
            age = (start - frames[k]["state"]["sample"]["ms"]) / 1000
            yield ("steered_pivot" if d >= 120 else "steered_turn"), age, seq[:j]


def bouts(frames):
    """One uninterrupted press from rest until the next observed quiet window.

    Require the same recorded gait while held, no camera command, jumps or
    transitions that need a client-specific request-to-application model.
    """
    for i, f in enumerate(frames[:-1]):
        a = f["state"]
        if (
            not grounded(f)
            or a["command"]["direction_active"]
            or a["velocity"]["xy_cm_s"] > 1
        ):
            continue
        if not frames[i + 1]["state"]["command"]["direction_active"]:
            continue
        if a["support"]["gait"] not in ("run", "walk"):
            continue
        seq = [a]
        released = False
        for row in frames[i + 1 :]:
            h, s = row.get("held") or {}, row["state"]
            if not grounded(row) or h.get("look_yaw") or h.get("look_pitch"):
                break
            if not 0 < s["sample"]["ms"] - seq[-1]["sample"]["ms"] <= 150:
                break
            if abs(s["pose"]["feet_xyz_cm"][2] - a["pose"]["feet_xyz_cm"][2]) > 15:
                break
            if s["command"]["direction_active"]:
                if (
                    released
                    or s["support"]["gait"] != a["support"]["gait"]
                    or s["command"]["sprint_requested"]
                ):
                    break
            else:
                released = True
            seq.append(s)
            if released and s["stationary"] and not s["command"]["direction_active"]:
                yield seq
                break


def measure(models, kind, age, seq):
    a = seq[0]
    p = a["pose"]
    x, y, z = p["feet_xyz_cm"]
    gait = a["support"]["gait"].capitalize()
    velocity = a["velocity"]["xyz_cm_s"][:2]
    frame = a["sample"]["seq"]
    last = seq[-1]
    lx, ly = last["pose"]["feet_xyz_cm"][:2]
    cmd = seq[1]["command"]
    start = a["sample"]["ms"]
    row = dict(
        seq=frame,
        gait=gait,
        speed=round(math.hypot(*velocity), 2),
        angle=round(delta(angle(seq[1]) + p["yaw"] - p["character_yaw"]), 2),
        strength=round(math.hypot(cmd["forward"], cmd["right"]), 3),
        measured_cm=round(math.hypot(lx - x, ly - y), 3),
        elapsed_ms=round(last["sample"]["ms"] - start, 3),
    )
    row["input"] = a["transport"] if kind == "stop" else seq[1]["transport"]
    for name, env in models.items():
        if isinstance(env, PostureEnv):
            env.transport = row["input"] if name == "posture" else "keys"
        kw = {"stride_time": age} if isinstance(env, PostureEnv) else {}
        env.reset(
            position=(x, y, z),
            velocity=velocity,
            character_yaw=p["character_yaw"],
            camera_yaw=p["yaw"],
            camera_pitch=p["pitch"],
            gait=gait,
            **kw,
        )
        if kind == "stop":
            s = env.wait(3.5, gait=gait)
            if s.moving:
                raise ValueError("Predicted stop has not settled")
        else:
            # Integrate at 60 Hz, also keeping the true tail of each observation interval.
            for before, after in zip(seq, seq[1:]):
                duration = (after["sample"]["ms"] - before["sample"]["ms"]) / 1000
                # Log time is rounded to microseconds. Avoid a spurious sub-microsecond tail.
                tick = round(duration * env.hz) / env.hz
                if tick > 0 and abs(duration - tick) <= 1.001e-6:
                    duration = tick
                c = after["command"]
                if name == "posture" and c["direction_active"]:
                    env.transport = after["transport"]
                s = env.step(
                    forward=c["forward"], right=c["right"], gait=gait, duration=duration
                )
        if kind == "bout":
            s = env.wait(3.5, gait=gait)
        row[name + "_cm"] = round(math.hypot(s.x - lx, s.y - ly), 4)
        row[name + "_yaw"] = round(
            abs(delta(s.character_yaw - last["pose"]["character_yaw"])), 4
        )
    return row


def stats(rows):
    def metrics(key):
        xs = sorted(r[key] for r in rows)
        return dict(
            median=round(median(xs), 3),
            p95=round(xs[math.ceil(0.95 * len(xs)) - 1], 3),
            mean=round(sum(xs) / len(xs), 3),
        )

    keys = ["base_cm", "kinematic_cm", "posture_cm", "base_yaw", "posture_yaw"]
    return dict(
        n=len(rows),
        episodes=len({r["episode"] for r in rows}),
        improved=sum(r["posture_cm"] < r["base_cm"] for r in rows),
        **{k: metrics(k) for k in keys},
    )


def run(inputs, out, character="Munin"):
    table = default_table()
    models = {
        "base": table.reference.env(character),
        "kinematic": PostureEnv(character, table=table),
        "posture": PostureEnv(character, table=table),
    }
    results = []
    completed = Counter()
    rejects = Counter()
    for split, eid, raw in inputs:
        data = [json.loads(line) for line in raw.splitlines()]
        if (
            data[0]["episode"] != eid
            or data[-1]["kind"] != "end"
            or not data[-1]["completed"]
        ):
            raise ValueError("Unexpected header or incomplete recording")
        completed[split] += 1
        frames = [r for r in data if r["kind"] == "frame"]
        for f in frames:
            f["state"]["transport"] = (
                "axis" if (f.get("held") or {}).get("analog") else "keys"
            )
        for kind, horizon, age, seq in events(frames, rejects):
            row = measure(models, kind, age, seq)
            results.append(
                dict(split=split, episode=eid, kind=kind, horizon=horizon, **row)
            )
        for kind, age, seq in steering(frames):
            row = measure(models, kind, age, seq)
            results.append(
                dict(split=split, episode=eid, kind=kind, horizon=200, **row)
            )
        for seq in bouts(frames):
            row = measure(models, "bout", 0.0, seq)
            results.append(
                dict(split=split, episode=eid, kind="bout", horizon="settled", **row)
            )
    if not results:
        raise ValueError("No comparable motion windows")
    out.mkdir(exist_ok=True, parents=True)
    with (out / "events.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0]))
        w.writeheader()
        w.writerows(results)
    report = dict(
        character_proxy=character,
        kernel=table.reference.catalog.fingerprint,
        curves=table.vector_id,
        episodes=completed,
        excluded_events=rejects,
        scope="Conditional replay of recorded commands, not per-engine-frame input.",
        groups={},
    )
    for split in completed:
        for kind, times in (
            ("start", (200, 500)),
            ("turn", (200, 500)),
            ("pivot", (200, 500)),
            ("stop", ("settled",)),
            ("bout", ("settled",)),
            ("steered_turn", (200,)),
            ("steered_pivot", (200,)),
        ):
            for t in times:
                group = [
                    r
                    for r in results
                    if (r["split"], r["kind"], r["horizon"]) == (split, kind, t)
                ]
                if group:
                    summary = stats(group)
                    key = f"{split}/{kind}/{t}"
                    report["groups"][key] = summary
                    print(
                        key,
                        len(group),
                        *[
                            round(summary[m]["median"], 2)
                            for m in (
                                "base_cm",
                                "kinematic_cm",
                                "posture_cm",
                                "base_yaw",
                                "posture_yaw",
                            )
                        ],
                    )
    (out / "metrics.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf8"
    )
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--timing", type=Path, default=DIST / "motion-timing/profile-v1.json"
    )
    p.add_argument("--drive", type=Path, default=ROOT / "logs/silver_city/drive")
    p.add_argument(
        "--evening", type=Path, default=DIST / "motion28-research/evening-holdout.json"
    )
    p.add_argument("--splits", nargs="+", default=["test", "evaluation", "evening"])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--character", default="Munin")
    args = p.parse_args()
    run(
        logs(args.timing, args.evening, args.drive, args.splits),
        args.out,
        args.character,
    )
