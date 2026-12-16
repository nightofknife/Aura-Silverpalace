"""Replay recorded PC key decisions in isolation, without connecting to the client."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.motion import GAITS  # noqa: E402
from plans.silver_city.pc_motion.posture import PostureEnv  # noqa: E402
from plans.silver_city.src.services.drive_look import recording_gain  # noqa: E402


def measures(values):
    vs = sorted(values)
    return dict(
        n=len(vs),
        median=round(median(vs), 3),
        p95=round(vs[math.ceil(0.95 * len(vs)) - 1], 3),
        peak=round(vs[-1], 3),
    )


def xy(row):
    return row["pose"]["feet_xyz_cm"][:2]


def direction(command):
    return math.atan2(command["right"], command["forward"])


def verify_freeze(frozen, records, root=ROOT):
    """Check the simulator sources and disjoint calibration indices without running any code from them."""
    for module, digest in frozen["sources"].items():
        if not module.startswith("plans.silver_city.pc_motion.") or not all(
            part.isidentifier() for part in module.split(".")
        ):
            raise ValueError("Unexpected simulator source")
        source = root.joinpath(*module.split(".")).with_suffix(".py")
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Simulator changed after freeze: {module}")
    known = set()
    hashes = set()
    for entry in frozen["indices"]:
        index = (root / entry["path"]).resolve()
        if not index.is_relative_to(root.resolve()):
            raise ValueError("Calibration index must belong to this project")
        raw = index.read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Calibration index digest mismatch")
        items = json.loads(raw)
        if len(items) != entry["count"]:
            raise ValueError("Unexpected number of calibration recordings")
        for record in items:
            known.add(record["episode"])
            hashes.add(record["sha256"])
    if len(known) != frozen["indexed"] or len(hashes) != len(known):
        raise ValueError("Calibration set size mismatch")
    if any(r["episode"] in known or r["sha256"] in hashes for r in records):
        raise ValueError("Calibration recordings cannot be used for independent validation")
    return len(known)


def reset(env, row):
    pose = row["pose"]
    return env.reset(
        position=pose["feet_xyz_cm"],
        velocity=row["velocity"]["xyz_cm_s"][:2],
        camera_yaw=pose["yaw"],
        camera_pitch=pose["pitch"],
        character_yaw=pose["character_yaw"],
        gait=row["support"]["gait"].capitalize(),
    )


def advance(env, cmd, dt):
    if hasattr(env, "advance"):
        return env.advance(cmd, dt)
    mode = "Sprint" if cmd["sprint"] else cmd["gait"].capitalize()
    if mode not in ("Run", "Walk", "Sprint"):
        raise ValueError("Need explicit gait decisions")
    tick = round(dt * env.hz) / env.hz
    if tick and abs(dt - tick) < 1.01e-6:
        dt = tick
    return env.step(cmd["forward"], cmd["right"], camera_dx=0.75 * cmd["look_yaw"], gait=mode, duration=dt)


def replay(env, rows, group, name, episode):
    active = [r for r in rows if r["kind"] == "frame" and r["phase"] == "active"]
    cmd = {r["based_on"]: r["command"] for r in rows if r["kind"] == "decision" and r["status"] == "accepted"}
    # Duplicate reads do not get a decision. Integrate the preceding action
    # to the next accepted state, with no extra camera pulse in between.
    active = [r for r in active if not r["state"]["sample"].get("duplicate")]
    states = [r["state"] for r in active]
    if not all(rows[-1]["summary"][k] for k in ("released", "stationary", "background")):
        raise ValueError("Incomplete PC recording")
    if len(states) < 2 or any(s["sample"]["seq"] not in cmd for s in states[:-1]):
        raise ValueError("No accepted control for a recorded interval")
    # The frozen PC models express yaw in units of a single 0.75-degree LOOK.
    # Convert only at the replay boundary. Keep recorded decisions normalized.
    gain = recording_gain(rows[0])
    actions = []
    for s in states[:-1]:
        action = cmd[s["sample"]["seq"]]
        if action.get("look_pitch"):
            raise ValueError("Pitch is outside the calibrated planar replay")
        actions.append({**action, "look_yaw": action["look_yaw"] * gain})
    if not active[0]["usable"] or not active[-1]["usable"]:
        raise ValueError("Invalid endpoints")
    times = [s["sample"]["ms"] / 1000 for s in states]
    dt = [b - a for a, b in zip(times, times[1:])]
    if min(dt) <= 0 or max(dt) > 0.15:
        raise ValueError("Broken control cadence")
    reset(env, states[0])
    offsets = []
    speeds = []
    body_errors = []
    modes = []
    for i, command in enumerate(actions):
        predicted = advance(env, command, dt[i])
        if active[i + 1]["usable"]:
            target = states[i + 1]
            offsets.append(math.dist(predicted.position[:2], xy(target)))
            speeds.append(abs(predicted.speed - target["velocity"]["xy_cm_s"]))
            body_errors.append(
                abs((predicted.character_yaw - target["pose"]["character_yaw"] + 180) % 360 - 180)
            )
            modes.append(GAITS[int(predicted.gait)].lower() == target["support"]["gait"])
    result = dict(
        group=group,
        case=name,
        episode=episode,
        decisions=len(actions),
        duration_s=round(sum(dt), 3),
        final_cm=round(offsets[-1], 3),
        peak_cm=round(max(offsets), 3),
        frames_used=len(offsets),
        mean_xy_cm=round(sum(offsets) / len(offsets), 3),
        mean_body_deg=round(sum(body_errors) / len(body_errors), 3),
        mean_speed_cm_s=round(sum(speeds) / len(speeds), 3),
        gait_agreement=round(sum(modes) / len(modes), 5),
        camera_error_deg=round(abs((predicted.camera_yaw - states[-1]["pose"]["yaw"] + 180) % 360 - 180), 3),
        release_speed_cm_s=states[-1]["velocity"]["xy_cm_s"],
    )
    angle0 = states[0]["pose"]["yaw"]
    travel = max(abs((s["pose"]["yaw"] - angle0 + 180) % 360 - 180) for s in states)
    result["manual_camera"] = any(
        r["kind"] == "input" and r["operation"] == "look" and any(r["value"]) for r in rows
    )
    result["observed_camera_travel_deg"] = round(travel, 3)
    result["camera_drift"] = not result["manual_camera"] and travel > 1.0
    predicted_coast = env.wait(3.5, gait=GAITS[int(predicted.gait)])
    reset(env, states[-1])
    stopped = env.wait(3.5, gait=states[-1]["support"]["gait"].capitalize())
    end = rows[-1]["summary"]["after"]["feet_xyz_cm"][:2]
    result.update(
        settled_full_cm=round(math.dist(predicted_coast.position[:2], end), 3),
        coast_history_cm=round(
            math.hypot(
                predicted_coast.x - predicted.x - (end[0] - xy(states[-1])[0]),
                predicted_coast.y - predicted.y - (end[1] - xy(states[-1])[1]),
            ),
            3,
        ),
        coast_error_cm=round(math.dist(stopped.position[:2], end), 3),
        coast_real_cm=round(math.dist(xy(states[-1]), end), 3),
    )
    windows = []
    for i in range(0, len(actions), 4):
        for steps in (4, 10):
            j = i + steps
            if j >= len(states) or not all(a["usable"] for a in active[i : j + 1]):
                continue
            s = states[i]
            a = direction(s["command"])
            change = max(abs((math.degrees(direction(c) - a) + 180) % 360 - 180) for c in actions[i:j])
            switched = any(c["gait"] != s["support"]["gait"] or c["sprint"] for c in actions[i:j])
            kind = (
                "start"
                if i == 0
                else "transition"
                if switched
                else "reverse"
                if change >= 135
                else "turn"
                if change >= 30
                else "steady"
            )
            reset(env, s)
            for k in range(i, j):
                predicted = advance(env, actions[k], dt[k])
            windows.append(
                dict(
                    kind=kind,
                    steps=steps,
                    ms=round((times[j] - times[i]) * 1000, 2),
                    error_cm=round(math.dist(predicted.position[:2], xy(states[j])), 3),
                    speed_error_cm_s=round(abs(predicted.speed - states[j]["velocity"]["xy_cm_s"]), 3),
                )
            )
    return result, windows


def evaluate(records, drive, backend="command"):
    if backend == "markers":
        from plans.silver_city.pc_motion.markers import CommandEnv

        env = CommandEnv("Munin", hz=60, transport="keys")
    elif backend == "continuity":
        from plans.silver_city.pc_motion.continuity import CommandEnv

        env = CommandEnv("Munin", hz=60, transport="keys")
    elif backend == "cadence":
        from plans.silver_city.pc_motion.cadence import CommandEnv

        env = CommandEnv("Munin", hz=60, transport="keys")
    elif backend == "command":
        from plans.silver_city.pc_motion.command import CommandEnv

        env = CommandEnv("Munin")
    elif backend == "posture":
        env = PostureEnv("Munin")
    else:
        raise ValueError("Unsupported PC simulator")
    results = []
    excluded = []
    seen = set()
    windows = defaultdict(list)
    for rec in records:
        eid = rec["episode"]
        if eid in seen or len(eid) != 32 or not all(c in "0123456789abcdef" for c in eid):
            raise ValueError("Invalid episode")
        seen.add(eid)
        data = (drive / (eid + ".jsonl")).read_bytes()
        if hashlib.sha256(data).hexdigest() != rec["sha256"]:
            raise ValueError("Recording digest mismatch")
        rows = [json.loads(b) for b in data.splitlines()]
        if rows[0]["episode"] != eid or rows[0]["hz"] != 20 or rows[-1].get("kind") != "end":
            raise ValueError("Mismatched PC recording")
        if not rows[-1]["completed"]:
            excluded.append(
                dict(
                    episode=eid,
                    case=rec["case"],
                    reason=rows[-1]["error"],
                    released=rows[-1]["summary"]["released"],
                )
            )
            continue
        if rows[-1]["summary"].get("system_input") is not False:
            raise ValueError("Need complete PC background runs")
        one, chunks = replay(env, rows, rec["group"], rec["case"], eid)
        results.append(one)
        for v in chunks:
            windows[f"{v['kind']}/{v['steps']}"].append(v)
    if not results:
        raise ValueError("No completed episodes")
    return dict(
        character_proxy=env.character,
        backend=getattr(env, "version", "posture"),
        curve_sha256=env.table.vector_id,
        kernel=env.table.reference.catalog.fingerprint,
        counts=len(results),
        excluded=excluded,
        measures={
            k: measures([r[k] for r in results])
            for k in (
                "final_cm",
                "peak_cm",
                "coast_error_cm",
                "coast_history_cm",
                "settled_full_cm",
                "camera_error_deg",
                "mean_xy_cm",
                "mean_speed_cm_s",
                "mean_body_deg",
                "gait_agreement",
            )
        },
        windows={
            k: {field: measures([v[field] for v in vs]) for field in ("error_cm", "ms", "speed_error_cm_s")}
            for k, vs in sorted(windows.items())
        },
        runs=results,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("recordings", type=Path, help="JSON array of group, case, episode and sha256")
    p.add_argument("report", type=Path)
    p.add_argument("--drive", type=Path, default=ROOT / "logs/silver_city/drive")
    available=("posture","command","cadence","continuity","markers")
    p.add_argument("--backend", choices=available, default="command")
    p.add_argument("--compare", choices=available)
    p.add_argument("--freeze", type=Path, help="Check frozen source and calibration manifest before scoring")
    args = p.parse_args()
    records = json.loads(args.recordings.read_text("utf8"))
    if args.freeze:
        frozen = json.loads(args.freeze.read_text("utf8"))
        count = verify_freeze(frozen, records)
    summary = evaluate(records, args.drive, args.backend)
    if args.freeze:
        if (
            frozen["model"] != summary["backend"]
            or frozen["character"] != summary["character_proxy"]
            or frozen["kernel"] != summary["kernel"]
            or frozen["vector"] != summary["curve_sha256"]
            or frozen["Hz"] != 60
            or frozen["camera_idle"] != 0
            or any(r.get("client") != frozen["client"] for r in records)
        ):
            raise ValueError("Simulator, recording or playback conditions differ from the freeze")
        summary["calibration_count"] = count
        summary["freeze_sha256"] = hashlib.sha256(args.freeze.read_bytes()).hexdigest()
    if args.compare:
        summary["baseline"] = evaluate(records, args.drive, args.compare)
    args.report.write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf8")
    print(summary["measures"])
    for key, val in summary["windows"].items():
        print(key, val["error_cm"])
