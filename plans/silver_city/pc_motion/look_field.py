"""Diagnostics for explicitly released W-only captures, including coast inside active.

The frozen model is only called through its normal read and simulation APIs.
The optional sprint hold and native-assist-off runs are counterfactuals. They
do not change reference scores, snapshots, model configuration or weights.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import statistics

from .look_validation import reset, wrap, err_stats, digest
from .validation import ROOT, DIST, read, records, extract, seconds, xy
from .look import CommandEnv
from ..motion import GAITS
from .posture import _value


def event_indices(rows, active, events, info):
    decisions = {
        q["decision"]: q["based_on"]
        for q in rows
        if q["kind"] == "decision" and q["status"] == "accepted"
    }
    locations = {a["state"]["sample"]["seq"]: i for i, a in enumerate(active)}

    def find(key, op):
        return [e for e in events if e["value"] == key and e["operation"] == op]

    down = find("w", "down")[0]
    up = find("w", "up")[-1]
    clear = [e for e in events if e["operation"] == "look" and not any(e["value"])]
    if not clear or up["sent_ms"] != info["last_W_up_ms"]:
        raise ValueError("Unverified W release or camera clear")
    d, u, z = [locations[decisions[e["decision"]]] for e in [down, up, clear[-1]]]
    if not (d < u < len(active) - 1 and active[u]["usable"]):
        raise ValueError("Expected W up before active ended")
    return d, u, z


def point(s, frame):
    row = frame["state"]
    pose = row["pose"]
    observed = xy(frame)
    calculated = s.position[:2]
    return dict(
        t=seconds(frame),
        actual=observed,
        pos=calculated,
        yaw=wrap(s.camera_yaw - pose["yaw"]),
        pitch=s.camera_pitch - pose["pitch"],
        angle=wrap(s.character_yaw - pose["character_yaw"]),
        error=math.dist(observed, calculated),
        speed=s.speed,
        v=row["velocity"]["xy_cm_s"],
        g=row["support"]["gait"],
        G=GAITS[int(s.gait)].lower(),
        clip=s.clip,
        age=s.clip_time,
        usable=frame["usable"],
    )


def simulate(header, active, actions, mode, *, hold=False, assist=True):
    engine = CommandEnv.from_header(header, response=mode, assist=assist)
    first = reset(engine, active[0]["state"])
    states = [point(first, active[0])]
    shift_start = None
    for a, b, command in zip(active[:-1], active[1:], actions, strict=True):
        if command["sprint"] and shift_start is None:
            shift_start = seconds(a)
        if not command["forward"] or command["gait"] == "walk":
            shift_start = None
        if (
            hold
            and shift_start is not None
            and seconds(a) - shift_start >= 2
            and not command["sprint"]
        ):
            command = {**command, "sprint": True, "gait": "run"}
        states.append(point(engine.advance(command, seconds(b) - seconds(a)), b))
    return states


def walkfit(e, observed):
    delay = e.phases["Moving"]["InputPersistTime"]
    samples = [
        (s["t"] - observed[0]["t"], s["v"])
        for s in observed[1:]
        if s["usable"] and s["t"] - observed[0]["t"] >= delay + 1 / 120
    ]
    options = []
    for key in ("WalkStopLU", "WalkStopRU"):
        c = e.table.clips[e.character_id][key]
        curve = e.table.curves[c["TranslationCurve"]]
        length = c["schedule"]["OverrideDuration"]

        def speed(t):
            if t < delay - 1e-6:
                return observed[0]["v"]
            inside = t - delay + offset
            if inside >= length:
                return 0.0
            return math.hypot(_value(curve["x"], inside), _value(curve["y"], inside))

        for i in range(round(c["markers"][1]["Time"] * 60) + 1):
            offset = i / 60
            rmse = math.sqrt(statistics.mean((v - speed(t)) ** 2 for t, v in samples))
            options.append((rmse, key, offset))
    score, key, offset = min(options)
    other = min(v for v in options if v[1] != key)
    return dict(
        clip=key,
        entry_s=round(offset, 4),
        rmse=round(score, 2),
        other_rmse=round(other[0], 2),
        delay_s=round(delay, 3),
    )


def event_diagnostics(events, obs, up):
    transitions = []
    held = None
    shuttle = None
    for action in events:
        t = action["sent_ms"] / 1000
        if t > up:
            continue
        val = action["value"]
        op = action["operation"]
        if val == "left_shift" and op == "up":
            nextst = next((r for r in obs if r["t"] >= t and r["g"] != "sprint"), None)
            if nextst:
                speeds = [r["v"] for r in obs if t <= r["t"] < nextst["t"]]
                shuttle = dict(
                    held_s=t - held,
                    next_gait=nextst["g"],
                    until_next_obs_ms=1000 * (nextst["t"] - t),
                    min_speed_after_release=min(speeds, default=None),
                    max_speed_after_release=max(speeds, default=None),
                )
            continue
        if val == "left_shift" and op == "down":
            held = t
            target = "sprint"
        elif op == "set_gait":
            target = val
        else:
            continue
        start = next(r for r in reversed(obs) if r["t"] <= t)
        bound = min(
            [
                e["sent_ms"] / 1000
                for e in events
                if e["sent_ms"] > action["sent_ms"]
                and e["operation"] in ("up", "set_gait")
            ]
            + [up]
        )
        span = [r for r in obs if t <= r["t"] < bound]
        event = dict(
            previous=start["g"],
            requested=target,
            ms=action["sent_ms"],
            initial_speed=start["v"],
            predicted_speed=start["speed"],
        )
        cap = {"walk": 150, "run": 450, "sprint": 701.003}[target]
        for key, speed, name in [("g", "v", "real"), ("G", "speed", "sim")]:
            first = next((r for r in span if r[key] == target), None)
            for i in range(len(span) - 1):
                a, b = span[i], span[i + 1]
                if (
                    a["t"] >= t
                    and a[key] == b[key] == target
                    and max(abs(a[speed] - cap), abs(b[speed] - cap)) <= cap * 0.1
                ):
                    break
            else:
                a = None
            event[name + "_first_ms"] = (
                round((first["t"] - t) * 1e3, 3) if first else None
            )
            event[name + "_cruise_ms"] = round((a["t"] - t) * 1e3, 3) if a else None
        transitions.append(event)
    return transitions, shuttle


def errors(states):
    sample = [s for s in states if s["usable"]]
    return {
        field: err_stats([abs(s[key]) for s in sample])
        for field, key in (
            ("yaw_deg", "yaw"),
            ("pitch_deg", "pitch"),
            ("body_deg", "angle"),
            ("xy_cm", "error"),
        )
    }


def diagnostics(info, rows, *, camera=None):
    active, _, commands = extract(rows)
    events = [q for q in rows if q["kind"] == "input"]
    d, u, z = event_indices(rows, active, events, info)
    header = rows[0]
    if camera is None:
        camera = CommandEnv.from_header(header)
    if camera.control_hz != 20 or camera.rate_profile == "legacy":
        raise ValueError("Expected a 20 Hz v1 or v2 drive recording")
    if any(c["right"] or c["forward"] not in [0, 1] for c in commands):
        raise ValueError("Not a W-only test")
    if commands[u]["forward"] or any(c["forward"] for c in commands[u:]):
        raise ValueError("W held after measured release")
    if any(c["look_pitch"] or c["look_yaw"] for c in commands[z:]):
        raise ValueError("Last look clear did not end the camera input")
    modes = {}
    for mode in ("instant", "lagged"):
        s = simulate(header, active, commands, mode)
        end = s[-1]
        modes[mode] = dict(
            before_w=errors(s[1 : d + 1]),
            w=errors(s[d + 1 : u + 1]),
            coast=errors(s[u + 1 :]),
            after_zero=errors(s[z + 1 :]),
            yaw_at_zero=abs(s[z]["yaw"]),
            release_xy_cm=s[u]["error"],
            end_xy_cm=end["error"],
            predicted_coast_cm=math.dist(s[u]["pos"], end["pos"]),
            gait_mismatch=sum(
                q["g"] != q["G"] for q in s[d + 1 : u + 1] if q["usable"]
            ),
        )
    tail = s[u:]
    settle = next(
        (
            q["t"] - s[u]["t"]
            for i, q in enumerate(tail[:-2])
            if all(f["v"] < 1 for f in tail[i : i + 3])
        ),
        None,
    )
    transitions, latch = event_diagnostics(events, s, info["last_W_up_ms"] / 1000)
    diag = {}
    if latch:
        held = simulate(header, active, commands, "lagged", hold=True)
        diag.update(hold_release_cm=held[u]["error"], hold_end_cm=held[-1]["error"])
    no_assist = simulate(header, active, commands, "lagged", assist=False)
    diag["no_assist_w"] = errors(no_assist[d + 1 : u + 1])
    return dict(
        case=info["case"],
        sha256=info["sha256"],
        active_frames=len(active),
        start_index=d,
        w_up_index=u,
        zero_index=z,
        ms_w_up=info["last_W_up_ms"],
        up_sample_gap_ms=info["last_W_up_ms"] - 1000 * s[u]["t"],
        w_duration_s=s[u]["t"] - s[d]["t"],
        coast_duration_s=tail[-1]["t"] - tail[0]["t"],
        look_clear_before_w_up_s=s[u]["t"] - s[z]["t"],
        real_stop_s=settle,
        real_coast_cm=math.dist(tail[0]["actual"], tail[-1]["actual"]),
        walk_clip=s[u + 1]["clip"],
        walk_curve_diagnostic=walkfit(camera, tail),
        movement=modes,
        transitions=transitions,
        sprint_latch=latch,
        what_if=diag,
    )


def report(index, drive):
    runs = []
    seen = set()
    profile = None
    for info in read(index):
        if not info.get("completed", False) or info["sha256"] in seen:
            raise ValueError("Expected unique, complete calibration captures")
        seen.add(info["sha256"])
        rows = records(drive, info)
        camera = CommandEnv.from_header(rows[0])
        if profile is not None and camera.rate_profile != profile:
            raise ValueError("Separate v1 and v2 calibration sets")
        profile = camera.rate_profile
        runs.append(diagnostics(info, rows, camera=camera))
    if not runs:
        raise ValueError("Empty calibration set")
    summary = {}
    for mode in ("instant", "lagged"):
        ms = [r["movement"][mode] for r in runs]
        summary[mode] = dict(
            w_yaw_mean_deg=statistics.mean(q["w"]["yaw_deg"]["mean"] for q in ms),
            w_yaw_median_deg=statistics.median(q["w"]["yaw_deg"]["mean"] for q in ms),
            pre_w_yaw_mean_deg=statistics.mean(
                q["before_w"]["yaw_deg"]["mean"] for q in ms
            ),
            after_zero_yaw_mean_deg=statistics.mean(
                q["after_zero"]["yaw_deg"]["mean"] for q in ms
            ),
            max_yaw_at_zero_deg=max(q["yaw_at_zero"] for q in ms),
            w_release_median_cm=statistics.median(q["release_xy_cm"] for q in ms),
            stop_median_cm=statistics.median(q["end_xy_cm"] for q in ms),
        )
    transitions = {}
    for row in runs:
        for t in row["transitions"]:
            transitions.setdefault(t["previous"] + "→" + t["requested"], []).append(t)
    timings = {}
    for key, group in transitions.items():
        timings[key] = {"count": len(group)}
        for field in (
            "real_first_ms",
            "sim_first_ms",
            "real_cruise_ms",
            "sim_cruise_ms",
        ):
            times = [q[field] for q in group if q[field] is not None]
            timings[key][field] = {
                "count": len(times),
                "median": statistics.median(times) if times else None,
            }
    return dict(
        model=camera.version,
        profile=profile,
        source_digest=digest(index),
        calibration=True,
        source=index.name,
        case_count=len(runs),
        summary=summary,
        timings=timings,
        runs=runs,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("index", type=Path)
    p.add_argument("--out", type=Path, default=DIST / "motion28-research")
    p.add_argument("--drive", type=Path, default=ROOT / "logs/silver_city/drive")
    args = p.parse_args()
    result = report(args.index, args.drive)
    args.out.mkdir(exist_ok=True, parents=True)
    (args.out / "look-field.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False),
        encoding="utf8",
    )
    with (args.out / "look-field.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "case",
                "response",
                "pre_W_yaw_mae_deg",
                "W_yaw_mae_deg",
                "W_pitch_mae_deg",
                "yaw_at_last_zero_deg",
                "after_zero_yaw_mae_deg",
                "W_up_xy_error_cm",
                "end_xy_error_cm",
                "observed_coast_cm",
                "simulated_coast_cm",
                "observed_stop_s",
                "simulated_clip",
                "fitted_clip",
                "fitted_entry_s",
                "fit_speed_rmse_cm_s",
            ]
        )
        for row in result["runs"]:
            fit = row["walk_curve_diagnostic"]
            for mode, q in row["movement"].items():
                data = [
                    row["case"],
                    mode,
                    q["before_w"]["yaw_deg"]["mean"],
                    q["w"]["yaw_deg"]["mean"],
                    q["w"]["pitch_deg"]["mean"],
                    q["yaw_at_zero"],
                    q["after_zero"]["yaw_deg"]["mean"],
                    q["release_xy_cm"],
                    q["end_xy_cm"],
                    row["real_coast_cm"],
                    q["predicted_coast_cm"],
                    row["real_stop_s"],
                    row["walk_clip"],
                    fit["clip"],
                    fit["entry_s"],
                    fit["rmse"],
                ]
                writer.writerow(
                    [round(v, 4) if isinstance(v, float) else v for v in data]
                )
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
