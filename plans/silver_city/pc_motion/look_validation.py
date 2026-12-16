"""Recompute the opt-in PC camera checks, reading only named local recordings."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import statistics

from ..motion import GAITS
from ..src.services import drive_look
from . import look, markers
from .look import CommandEnv
from .markers import CommandEnv as Old
from .validation import ROOT, DIST, read, records, extract, checked_bytes, seconds

TEMPLATE = Path(__file__).resolve().parents[1] / "map-viewer/src/look-accuracy.html"
DEFAULT_OUT = DIST / "motion28-research"
DEFAULT_FIELD = ROOT / "logs/silver_city/walk_mode_20261216"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wrap(d):
    return (d + 180) % 360 - 180


def reset(e, state):
    p = state["pose"]
    return e.reset(
        position=p["feet_xyz_cm"],
        velocity=state["velocity"]["xyz_cm_s"][:2],
        camera_yaw=p["yaw"],
        camera_pitch=p["pitch"],
        character_yaw=p["character_yaw"],
        gait=state["support"]["gait"].title(),
    )


def assert_match(before, after):
    if (
        bytes(before) != bytes(after)
        or before.clip != after.clip
        or before.phase != after.phase
    ):
        raise ValueError(f"Original movement changed at t={before.time:.6f}")


def legacy(manifest, extra, drive, checks):
    """Compare every observable physics frame, including the release forecast."""
    spec = read(manifest)
    for name, value in spec["sources"].items():
        if not name.startswith("plans.silver_city.pc_motion."):
            raise ValueError("Unexpected source")
        checked_bytes(ROOT / (name.replace(".", "/") + ".py"), value)
    meta = read(extra)
    if meta["backend"] != markers.MODEL_VERSION:
        raise ValueError("Expected 0.2.3 independent comparison")
    batch = extra.with_name(meta["input_index"])
    sources = [(ROOT / x["path"], x["sha256"]) for x in spec["indices"]] + [
        (batch, meta["index_sha256"])
    ]
    old = Old()
    results = []
    frames = 0
    seen = set()
    for index, sha256 in sources:
        for info in json.loads(checked_bytes(index, sha256)):
            if not info.get("completed", True):
                continue
            if info["episode"] in seen:
                raise ValueError("Repeated legacy input")
            seen.add(info["episode"])
            rows = records(drive, info)
            header = rows[0]
            if "look_response" in header:
                raise ValueError("New command profile in legacy set")
            new = CommandEnv.from_header(header)
            dyn = CommandEnv.from_header(header, response="lagged")
            active, _, cmd = extract(rows)
            for env in (old, new, dyn):
                reset(env, active[0]["state"])
            errors = []
            yaw = []
            for a, b, c in zip(active[:-1], active[1:], cmd, strict=True):
                dt = seconds(b) - seconds(a)
                before = old.advance(c, dt, record=True)
                after = new.advance(c, dt, record=True)
                for s, t in zip(before, after, strict=True):
                    assert_match(s, t)
                    frames += 1
                v = dyn.advance(c, dt)
                if not b["usable"]:
                    continue
                p = b["state"]["pose"]
                xy = p["feet_xyz_cm"][:2]
                errors.append([math.dist(x.position[:2], xy) for x in (after[-1], v)])
                yaw.append([abs(wrap(x.camera_yaw - p["yaw"])) for x in (after[-1], v)])
            for s, t in zip(
                old.wait(3.5, gait=GAITS[int(old.state.gait)], record=True),
                new.wait(3.5, gait=GAITS[int(new.state.gait)], record=True),
                strict=True,
            ):
                assert_match(s, t)
                frames += 1
            results.append(
                dict(
                    decisions=len(cmd),
                    manual_yaw=any(c.get("look_yaw") for c in cmd),
                    forward_only=all(
                        c.get("forward") in (0, 1) and not c.get("right") for c in cmd
                    ),
                    end_cm=errors[-1],
                    mean_yaw_deg=[statistics.mean(x) for x in zip(*yaw)],
                )
            )
            if results[-1]["manual_yaw"] and results[-1]["forward_only"]:
                case = analyse(rows, f"旧版 W · {info['group']} / {info['case']}")
                case["sha256"] = info["sha256"]
                checks.append(case)

    def aggregate(items):
        return dict(
            count=len(items),
            mean_abs_yaw_deg=[
                statistics.mean(x) for x in zip(*(r["mean_yaw_deg"] for r in items))
            ],
            median_end_cm=[
                statistics.median(x) for x in zip(*(r["end_cm"] for r in items))
            ],
        )

    selected = [r for r in results if r["manual_yaw"]]
    return dict(
        count=len(results),
        frames=frames,
        decisions=sum(r["decisions"] for r in results),
        byte_mismatches=0,
        order=["instant", "lagged"],
        manual=aggregate(selected),
        forward_only=aggregate([r for r in selected if r["forward_only"]]),
    )


def gains(path):
    """The console probe reported already averaged angles per repetition."""
    samples = []
    for row in map(json.loads, path.read_bytes().splitlines()):
        if row["event"] != "gain":
            continue
        factor = (row["repeat"] + 1) / 2
        yaw = row["yaw"] * factor * look.YAW_DEGREES
        pitch = row["pitch"] * factor * look.PITCH_DEGREES
        samples.append(
            [
                row["repeat"],
                row["yaw"],
                row["pitch"],
                row["dyaw"],
                row["dpitch"],
                yaw,
                pitch,
            ]
        )
    if not samples:
        raise ValueError("Missing settled calibration angles")
    return dict(
        count=len(samples),
        paired=sum(bool(s[1] and s[2]) for s in samples),
        max_yaw_error=max(abs(s[3] - s[5]) for s in samples),
        max_pitch_error=max(abs(s[4] - s[6]) for s in samples),
        cols=[
            "repeat",
            "yaw",
            "pitch",
            "observed_yaw",
            "observed_pitch",
            "expected_yaw",
            "expected_pitch",
        ],
        samples=samples,
    )


def err_stats(values):
    if not values:
        return None
    order = sorted(values)
    return dict(
        mean=statistics.mean(order),
        median=statistics.median(order),
        p95=order[math.ceil(len(order) * 0.95) - 1],
        maximum=order[-1],
    )


def analyse(rows, name):
    active, coast, controls = extract(rows)
    origin = active[0]["state"]
    models = [
        CommandEnv.from_header(rows[0], response=mode) for mode in ("instant", "lagged")
    ]
    prior = [reset(e, origin) for e in models]
    last_angles = [(origin["pose"]["yaw"], origin["pose"]["pitch"])] * 3
    cumulative = [[0.0, 0.0] for _ in range(3)]
    frames = [[0] * 12]
    elapsed = seconds(active[0])
    metrics = [dict(yaw=[], pitch=[], xy=[]) for _ in models]
    after = [f for f in coast if seconds(f) > seconds(active[-1])]
    for n, frame in enumerate([*active[1:], *after]):
        t = seconds(frame)
        dt = t - elapsed
        if not 0 < dt <= 0.25:
            raise ValueError(f"Invalid cadence in {name}")
        cmd = controls[n] if n < len(controls) else {}
        before = frame["state"]["pose"]
        for i, e in enumerate(models):
            prior[i] = e.advance(cmd, dt)
            if n < len(controls) and frame["usable"]:
                metrics[i]["yaw"].append(abs(wrap(prior[i].camera_yaw - before["yaw"])))
                metrics[i]["pitch"].append(abs(prior[i].camera_pitch - before["pitch"]))
                metrics[i]["xy"].append(
                    math.dist(prior[i].position[:2], before["feet_xyz_cm"][:2])
                )
        angles = [
            (before["yaw"], before["pitch"]),
            *((s.camera_yaw, s.camera_pitch) for s in prior),
        ]
        for q, new, old in zip(cumulative, angles, last_angles, strict=True):
            q[0] += wrap(new[0] - old[0])
            q[1] += new[1] - old[1]
        last_angles = angles
        frames.append(
            [
                round(t - seconds(active[0]), 6),
                *[round(a[0], 6) for a in cumulative],
                *[round(a[1], 6) for a in cumulative],
                cmd.get("look_yaw", 0),
                cmd.get("look_pitch", 0),
                *[
                    round(math.dist(s.position[:2], before["feet_xyz_cm"][:2]), 4)
                    for s in prior
                ],
                int(frame["usable"]),
            ]
        )
        elapsed = t
    if not controls or len(frames) <= len(controls) + 1:
        raise ValueError("Missing release observations")
    n = len(controls)
    result = dict(
        name=name,
        model=models[0].version,
        profile=models[0].rate_profile,
        gain=models[0].gain,
        hz=models[0].control_hz,
        release=n,
        active_s=frames[n][0],
        last_time_s=frames[-1][0],
        unwrapped_yaw=frames[-1][1],
        unwrapped_pitch=frames[-1][4],
        summary=[{k: err_stats(v) for k, v in sample.items()} for sample in metrics],
        terminal_deg=[abs(frames[n][j] - frames[n][1]) for j in (2, 3)],
        settled_deg=[abs(frames[-1][j] - frames[-1][1]) for j in (2, 3)],
        release_xy=frames[n][9:11],
        settled_xy=frames[-1][9:11],
        frames=frames,
    )
    return result


def spins(speed, spin, drive):
    source = read(speed)
    info = next(
        r
        for r in map(json.loads, spin.read_bytes().splitlines())
        if r["event"] == "spin"
    )
    series = []
    for entry in source["runs"]:
        rows = records(drive, entry)
        events = [r for r in rows if r["kind"] == "input" and r["operation"] == "look"]
        if (
            not events
            or any(r["result"] != "acknowledged" for r in events)
            or any(events[-1]["value"])
        ):
            raise ValueError("Unconfirmed LOOK commands")
        trial = analyse(rows, "原地左转")
        dt = (events[-1]["sent_ms"] - events[0]["sent_ms"]) / 1000
        rate = -trial["unwrapped_yaw"] / dt
        if (
            abs(rate - entry["avg_deg_s"]) > 0.002
            or trial["gain"] != entry["gain"]
            or trial["release"] != entry["nonzero_requests"]
        ):
            raise ValueError("Reference timing or gain mismatch")
        trial.update(issued_seconds=dt, observed_deg_s=rate, sha256=entry["sha256"])
        if trial["profile"] == look.LEGACY_PROFILE and (
            entry["episode"] != info["episode"] or abs(dt - info["active_sec"]) > 0.002
        ):
            raise ValueError("Cross-check of independent timing failed")
        series.append(trial)
    return series


def offline_rate_check():
    """Measure the current default without consuming a field recording."""
    env = CommandEnv()
    levels = {look.detent(i / look.GRID) for i in range(-look.GRID, look.GRID + 1)}
    full, smallest = [], []
    for direction in (-1, 1):
        # Munin's pitch limits are -60 and +35. Centre the 64° sweep at zero.
        start = -32 * direction
        env.reset(camera_pitch=start)
        for _ in range(env.control_hz):
            s = env.drive("stop", direction, direction)
        full.append([s.camera_yaw, s.camera_pitch - start])
        env.reset()
        s = env.drive("stop", direction / look.GRID, direction / look.GRID)
        smallest.append([s.camera_yaw, s.camera_pitch])
    for actual, target in ((full, (120, 64)), (smallest, (0.06, 0.032))):
        for direction, angles in zip((-1, 1), actual, strict=True):
            for value, limit in zip(angles, target, strict=True):
                if abs(value - direction * limit) > 1e-8:
                    raise ValueError("Unexpected v2 axis response")
    if len(levels) != 201:
        raise ValueError("Expected 201 normalized input levels")
    # Start each joint pulse at neutral to exclude wrapping and pitch limits.
    greatest = 0.0
    for yaw in levels:
        for pitch in levels:
            env.reset()
            frame = env.drive("stop", yaw, pitch)
            error = math.dist(
                (frame.camera_yaw, frame.camera_pitch), (6 * yaw, 3.2 * pitch)
            )
            if not math.isfinite(error) or error > 1e-8 or frame.speed != 0:
                raise ValueError(f"Unexpected camera coupling at {yaw}, {pitch}")
            greatest = max(greatest, error)
    return dict(
        source="simulation",
        profile=env.rate_profile,
        model=env.version,
        response=env.profile.response,
        hz=env.control_hz,
        axis_order=["yaw", "pitch"],
        levels=len(levels),
        input_pairs=len(levels) ** 2,
        max_pair_error_deg=greatest,
        increment=1 / look.GRID,
        full_dps=[round(x, 8) for x in full[1]],
        detent_degrees=[round(x, 8) for x in smallest[1]],
    )


def stationary_v2(raw, segments):
    """Check six pulses from one explicitly supplied stationary recording."""
    rows = list(map(json.loads, raw.read_bytes().splitlines()))
    sidecar = list(map(json.loads, segments.read_bytes().splitlines()))
    source = [r["episode"] for r in sidecar if r["event"] == "drive"]
    trials = [r for r in sidecar if r["event"] == "trial"]
    if (
        source != [rows[0]["episode"]]
        or not rows[-1].get("completed")
        or rows[0]["hz"] != 20
        or len(trials) != 6
    ):
        raise ValueError("Expected the complete stationary v2 calibration")
    trial = analyse(rows, "v2 原地双轴")
    if trial["profile"] != look.PROFILE:
        raise ValueError("Expected a v2 recording")
    active, _, commands = extract(rows)
    origin = active[0]["state"]["pose"]["feet_xyz_cm"]
    foot = max(
        math.dist(origin, r["state"]["pose"]["feet_xyz_cm"])
        for r in rows
        if r["kind"] == "frame"
    )
    if foot > 0.01 or any(c["forward"] or c["right"] for c in commands):
        raise ValueError("Unexpected movement in a stationary test")
    events = {
        r["decision"]: r
        for r in rows
        if r["kind"] == "input" and r["operation"] == "look"
    }
    accepted = [
        r["decision"]
        for r in rows
        if r["kind"] == "decision" and r["status"] == "accepted"
    ]
    axes = [(c["look_yaw"], c["look_pitch"]) for c in commands]
    starts = [
        i
        for i, pair in enumerate(axes)
        if any(pair) and (not i or not any(axes[i - 1]))
    ]
    frames, parts = trial["frames"], []
    for i, (start, ref) in enumerate(zip(starts, trials, strict=True)):
        end = start + ref["calls"]
        stop = starts[i + 1] if i + 1 < len(starts) else len(commands)
        pair = tuple(ref["axes"])
        if (
            not start < end < stop
            or axes[start:end] != [pair] * (end - start)
            or any(axes[end])
        ):
            raise ValueError("Stationary pulse boundary mismatch")
        issued = [events[n] for n in accepted[start : end + 1]]
        # LOOK events list pitch first, opposite to the command tuple.
        if (
            len(issued) != end - start + 1
            or any(q["result"] != "acknowledged" for q in issued)
            or any(tuple(q["value"]) != pair[::-1] for q in issued[:-1])
            or any(issued[-1]["value"])
        ):
            raise ValueError("Unconfirmed stationary input")
        dt = (issued[-1]["sent_ms"] - issued[0]["sent_ms"]) / 1000
        delta = [frames[stop][j] - frames[start][j] for j in (1, 4)]
        if (
            dt <= 0
            or abs(dt - ref["seconds"]) > 1e-6
            or math.dist(delta, (ref["yaw"], ref["pitch"])) > 3e-6
        ):
            raise ValueError("Stationary reference timing or angle mismatch")
        parts.append(
            dict(
                axes=pair,
                calls=end - start,
                seconds=dt,
                start=start,
                zero=end,
                settled=stop,
                degrees=delta,
                dps=[v / dt for v in delta],
                remaining_deg=[frames[stop][j] - frames[end][j] for j in (1, 4)],
            )
        )
    if [p["calls"] for p in parts] != [1, 1, 20, 20, 8, 8] or [
        p["axes"] for p in parts
    ] != [
        (0.01, 0.01),
        (-0.01, -0.01),
        (-1, 0),
        (1, 0),
        (0, -1),
        (0, 1),
    ]:
        raise ValueError("Unexpected stationary sequence")
    errors = {}
    for axis, value, command in (("yaw", 1, 7), ("pitch", 4, 8)):
        full = [
            f for f in frames[1 : len(commands) + 1] if f[11] and abs(f[command]) == 1
        ]
        errors[axis] = [
            err_stats([abs(f[value + j] - f[value]) for f in full]) for j in (1, 2)
        ]
    last = parts[-1]["zero"]
    trial.update(
        sha256=digest(raw),
        stationary=parts,
        full_axis_errors=errors,
        max_feet_cm=foot,
        total_actions=len(commands),
        release=last,
        active_s=frames[last][0],
        release_xy=frames[last][9:11],
        terminal_deg=[abs(frames[last][j] - frames[last][1]) for j in (2, 3)],
    )
    return trial


def execute(args):
    probes = spins(args.speed, args.spin, args.drive)
    checks = [*probes]
    regression = legacy(args.manifest, args.legacy_audit, args.drive, checks)
    field = None
    if args.field is not None:
        # For these inputs W up is inside active. Keep later samples and use
        # the accepted decision's pre-state, not the last active position.
        field = read(args.out / "look-field.json")
        if field["source_digest"] != digest(args.field) or field.get("profile") not in (
            look.LEGACY_PROFILE,
            look.PROFILE,
        ):
            raise ValueError("Regenerate look_field with the same index and model")
        for row, stats in zip(read(args.field), field["runs"], strict=True):
            if row["sha256"] != stats["sha256"]:
                raise ValueError("Changed field trace")
            rec = analyse(records(args.drive, row), "高速 W · " + row["case"])
            if rec["model"] != field["model"] or rec["profile"] != field["profile"]:
                raise ValueError("Mismatched field calibration profile")
            up = stats["w_up_index"]
            rec.update(
                sha256=row["sha256"],
                w_down=stats["start_index"],
                zero=stats["zero_index"],
                total_actions=rec["release"],
                release=up,
                active_s=rec["frames"][up][0],
                release_xy=rec["frames"][up][9:11],
                terminal_deg=[
                    abs(rec["frames"][up][j] - rec["frames"][up][1]) for j in (2, 3)
                ],
            )
            for i, key in enumerate(("instant", "lagged")):
                if (
                    abs(rec["release_xy"][i] - stats["movement"][key]["release_xy_cm"])
                    > 0.001
                ):
                    raise ValueError("W up endpoint mismatch")
                rec["summary"][i]["yaw"] = stats["movement"][key]["w"]["yaw_deg"]
                rec["summary"][i]["pitch"] = stats["movement"][key]["w"]["pitch_deg"]
                rec["summary"][i]["xy"] = stats["movement"][key]["w"]["xy_cm"]
            checks.append(rec)
    if args.stationary_v2:
        checks.append(stationary_v2(*args.stationary_v2))
    for path in args.calibration:
        for row in read(path):
            if not row.get("completed", True):
                continue
            rec = analyse(records(args.drive, row), row["case"])
            rec["sha256"] = row["sha256"]
            checks.append(rec)
    if len({q["sha256"] for q in checks}) != len(checks):
        raise ValueError("Duplicate camera recording")
    actor = CommandEnv()
    meta = dict(
        version=actor.version,
        base=markers.MODEL_VERSION,
        model_sha256=digest(Path(look.__file__)),
        base_sha256=digest(Path(markers.__file__)),
        drive_profile_sha256=digest(Path(drive_look.__file__)),
        kernel=actor.catalog.fingerprint,
        vectors=actor.table.vector_id,
        control_hz=actor.control_hz,
        profile=drive_look.look_profile(actor.control_hz),
        offline_check=offline_rate_check(),
        gain_check=gains(args.gains),
        legacy=regression,
        field=field,
        inputs=[
            dict(name=x.name, sha256=digest(x))
            for x in [
                args.speed,
                args.spin,
                args.gains,
                args.manifest,
                args.legacy_audit,
                *([args.field] if args.field else []),
                *args.stationary_v2,
                *args.calibration,
            ]
        ],
        frame_fields=[
            "time_s",
            "real_yaw",
            "direct_yaw",
            "lag_yaw",
            "real_pitch",
            "direct_pitch",
            "lag_pitch",
            "look_yaw",
            "look_pitch",
            "direct_xy_cm",
            "lag_xy_cm",
            "usable",
        ],
        order=["instant", "lagged"],
        trials=[{k: v for k, v in r.items() if k != "frames"} for r in checks],
    )
    return meta, checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--speed", type=Path, default=DIST / "pc-field-20261216/yaw-speed.json"
    )
    parser.add_argument(
        "--spin", type=Path, default=DEFAULT_FIELD / "spin_fast100.jsonl"
    )
    parser.add_argument(
        "--gains", type=Path, default=DEFAULT_FIELD / "look_gain02.jsonl"
    )
    parser.add_argument(
        "--manifest", type=Path, default=DEFAULT_OUT / "freeze-v023.json"
    )
    parser.add_argument(
        "--legacy-audit",
        type=Path,
        default=DIST / "pc-follow-20261216/audit-v023-report.json",
    )
    parser.add_argument("--drive", type=Path, default=ROOT / "logs/silver_city/drive")
    parser.add_argument("--calibration", type=Path, action="append", default=[])
    parser.add_argument(
        "--stationary-v2",
        type=Path,
        nargs=2,
        default=(),
        metavar=("RAW", "SEGMENTS"),
        help="Check the released v2 stationary drive and its six-trial sidecar",
    )
    parser.add_argument(
        "--field",
        type=Path,
        help="Released W-only index already checked with look_field",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    metadata, traces = execute(args)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "look-validation.json").write_text(
        json.dumps(metadata, indent=2, allow_nan=False, ensure_ascii=False),
        encoding="utf8",
    )
    template = TEMPLATE.read_text(encoding="utf8")
    if template.count("/*CAMERA_DATA*/") != 1:
        raise ValueError("Invalid camera template")
    data = json.dumps(
        dict(info=metadata, runs=traces),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    (args.out / "look-accuracy.html").write_text(
        template.replace("/*CAMERA_DATA*/", data.replace("<", r"\u003c")),
        encoding="utf8",
    )
    print(metadata["version"], metadata["legacy"])
    for item in traces:
        print(item["name"], item["gain"], item["release"], item["terminal_deg"])


if __name__ == "__main__":
    main()
