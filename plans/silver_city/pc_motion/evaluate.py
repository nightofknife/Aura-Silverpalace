"""Offline PC trace analysis. Only observables are labeled measured."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import statistics
from pathlib import Path

from .capture import BUTTONS, COMMANDS, REQUIRED
from .profile import PCReference


def wrap(deg):
    return (deg + 180) % 360 - 180


def stats(numbers):
    values = sorted(float(v) for v in numbers)
    if not values:
        return None
    return {
        "min": values[0],
        "mean": statistics.fmean(values),
        "median": statistics.median(values),
        "p95": values[math.ceil(0.95 * len(values)) - 1],
        "max": values[-1],
    }


def lag_update(rendered, previous, current, dt, rate, *, algorithm="exponential", substep=1 / 120):
    """Candidate observations only. No assumption that these functions drive PC input."""
    if rate <= 0 or algorithm == "direct":
        return current
    if algorithm == "exponential":
        return wrap(rendered + wrap(current - rendered) * (-math.expm1(-rate * dt)))
    if algorithm == "per_frame":
        return wrap(rendered + wrap(current - rendered) * min(1.0, rate * dt))
    if algorithm == "substep_ramp":
        if not (substep >= 1e-6 and dt > 0):
            raise ValueError("invalid step")
        # Probe a linearly changing control rotation with fixed-size substeps.
        delta = wrap(current - previous)
        t = 0.0
        while t < dt:
            h = min(dt - t, substep)
            t += h
            target = previous + delta * (t / dt)
            rendered = wrap(rendered + wrap(target - rendered) * min(1.0, rate * h))
        return rendered
    raise ValueError("unknown candidate")


def samples(path):
    rows = []
    with Path(path).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        fields = reader.fieldnames or []
        missing = set(("time", "character", *REQUIRED)) - set(fields)
        if missing:
            raise ValueError("缺少观测列 " + ", ".join(sorted(missing)))
        if len(set(fields)) != len(fields):
            raise ValueError("观测列重复")
        simulator = "yaw_blending" in fields or "pitch_blending" in fields
        for line, raw in enumerate(reader, 2):
            if None in raw:
                raise ValueError(f"第 {line} 行列数异常")
            item = {
                k: (raw.get(k) or "").strip()
                for k in ("character", "gait", "view", "source", "build")
            }
            if simulator:
                item["source"] = "simulation"
            if not item["source"]:
                item["source"] = "unknown"
            if not item["view"]:
                item["view"] = "explore"
            if not item["character"]:
                raise ValueError(f"第 {line} 行无角色")
            for key in (
                "time",
                *REQUIRED,
                "control_yaw",
                "control_pitch",
                "vx",
                "vy",
                "feet_z",
                "yaw_idle",
                "forward",
                "right",
                "camera_dx",
                "camera_dy",
                "look_activity",
                "focused",
                "frame",
                "fov",
                "zoom",
                *BUTTONS,
            ):
                value = (raw.get(key) or "").strip()
                if not value:
                    if key in (*REQUIRED, "time"):
                        raise ValueError(f"第 {line} 行缺少 {key}")
                    continue
                v = float(value)
                if not math.isfinite(v):
                    raise ValueError(f"第 {line} 行 {key} 非有限")
                item[key] = v
            if rows:
                if any(rows[-1][k] != item[k] for k in ("character", "view", "build", "source")):
                    raise ValueError("同一段记录内不能更换角色、视图、版本或数据来源，请先切分")
                if item["time"] <= rows[-1]["time"]:
                    raise ValueError("时间必须严格递增")
                if "frame" in item and "frame" in rows[-1] and item["frame"] <= rows[-1]["frame"]:
                    raise ValueError("物理帧号重复或倒序")
            if "frame" in item and (not item["frame"].is_integer() or item["frame"] < 0):
                raise ValueError("帧号应为非负整数")
            if ("vx" in item) != ("vy" in item):
                raise ValueError("速度分量需成对提供")
            if item.get("yaw_idle", 0) < 0:
                raise ValueError("镜头空闲时间不能为负数")
            if any(item.get(k, 0) not in (0, 1) for k in (*BUTTONS, "focused")):
                raise ValueError("按键和焦点必须是 0 或 1")
            if item["gait"] and item["gait"] not in ("Walk", "Run", "Sprint"):
                raise ValueError(f"第 {line} 行步态无效")
            if (
                max(abs(item.get("forward", 0)), abs(item.get("right", 0))) > 1
                or item.get("look_activity", 0) < 0
            ):
                raise ValueError(f"第 {line} 行输入超出范围")
            rows.append(item)
    if len(rows) < 2:
        raise ValueError("需至少两帧")
    return rows


def lag_candidates(rows, pc, mobile, substep):
    if any("control_yaw" not in row for row in rows):
        return None
    change = sum(
        abs(wrap(r["control_yaw"] - l["control_yaw"])) for l, r in zip(rows, rows[1:], strict=False)
    )
    if change < 1e-6:
        return {"status": "insufficient_turn"}
    choices = [("direct", 0.0)] + [
        (kind, k)
        for kind in ("per_frame", "exponential", "substep_ramp")
        for k in dict.fromkeys((pc, mobile))
    ]
    tests = []
    for method, k in choices:
        y = rows[0]["camera_yaw"]
        errors = []
        for a, b in zip(rows, rows[1:], strict=False):
            y = lag_update(
                y,
                a["control_yaw"],
                b["control_yaw"],
                b["time"] - a["time"],
                k,
                algorithm=method,
                substep=substep,
            )
            errors.append(abs(wrap(y - b["camera_yaw"])))
        tests.append({"algorithm": method, "coefficient": k, "yaw_error_deg": stats(errors)})
    return {
        "status": "diagnostic_only",
        "control_turn_deg": change,
        "candidates": sorted(tests, key=lambda t: t["yaw_error_deg"]["mean"]),
    }


def first_move(rows):
    for i, r in enumerate(rows[1:], 1):
        if math.hypot(r["forward"], r["right"]) > 1e-4:
            return i
    return None


def command_metrics(rows):
    """First input plateau, starting at the pose immediately before the first active update."""
    i = first_move(rows)
    if i is None:
        return None
    before = rows[i - 1]
    start = before["time"]

    def dist(x, y):
        return math.hypot(x["x"] - y["x"], x["y"] - y["y"])

    def active(r):
        return math.hypot(r["forward"], r["right"]) > 1e-4

    def same_direction(r):
        a = rows[i]
        return abs(r["forward"] - a["forward"]) < 1e-4 and abs(r["right"] - a["right"]) < 1e-4

    release = next((n for n in range(i + 1, len(rows)) if not same_direction(rows[n])), len(rows))
    result = {
        "hold_seconds": rows[release - 1]["time"] - start,
        "input_offset_s": start - rows[0]["time"],
        "forward": rows[i]["forward"],
        "right": rows[i]["right"],
        "termination": "end_of_trace"
        if release == len(rows)
        else "change"
        if active(rows[release])
        else "release",
    }
    for target in (0.10, 0.25, 0.50, 1.0, 2.0):
        for j in range(i, release):
            end, begin = rows[j], rows[j - 1]
            if end["time"] - start < target - 1e-8:
                continue
            w = min(1, max(0, (target + start - begin["time"]) / (end["time"] - begin["time"])))
            point = {k: begin[k] + (end[k] - begin[k]) * w for k in ("x", "y")}
            result[f"displacement_{target:g}s_cm"] = dist(point, before)
            break
    if result["termination"] == "release":
        boundary = rows[release - 1]
        nstop = 0
        for j in range(release, len(rows)):
            if active(rows[j]):
                break
            dt = rows[j]["time"] - rows[j - 1]["time"]
            nstop = nstop + 1 if dist(rows[j], rows[j - 1]) / dt <= 1.0 else 0
            if nstop == 3:
                first = rows[j - 2]
                result.update(
                    release_extra_cm=dist(first, boundary),
                    stationary_after_ms=(first["time"] - boundary["time"]) * 1000.0,
                )
                break
    return result


def raw_keyboard_metrics(rows):
    """Independent button timing. Never fabricate a gait or camera command from a key."""
    if not all(set("wasd").issubset(r) for r in rows[1:]):
        return None
    raw = [rows[0], *(dict(r, forward=r["w"] - r["s"], right=r["d"] - r["a"]) for r in rows[1:])]
    return command_metrics(raw)


def residuals(measured, predicted):
    origin = measured[0]["time"]
    for a, b in zip(measured, predicted, strict=True):
        yield dict(
            elapsed_s=a["time"] - origin,
            frame=a.get("frame"),
            delta_x_cm=b["x"] - a["x"],
            delta_y_cm=b["y"] - a["y"],
            delta_z_cm=b["z"] - a["z"],
            xy_error_cm=math.hypot(b["x"] - a["x"], b["y"] - a["y"]),
            body_error_deg=wrap(b["character_yaw"] - a["character_yaw"]),
            yaw_error_deg=wrap(b["camera_yaw"] - a["camera_yaw"]),
            pitch_error_deg=wrap(b["camera_pitch"] - a["camera_pitch"]),
        )


def follow_metrics(rows, field="camera_yaw"):
    """Observed yaw movement relative to the beginning of a no-look interval, not its cause."""
    if any(field not in row for row in rows):
        return None
    k = first_move(rows)
    if k is None:
        return None
    start = rows[k - 1]
    turns = []
    for row in rows[k:]:
        if row["look_activity"] or row["camera_dx"] or row["camera_dy"]:
            break
        turns.append((row["time"] - start["time"], wrap(row[field] - start[field])))
    if not turns:
        return None
    first = next((t for t, y in turns if abs(y) >= 0.1), None)
    return dict(window_s=turns[-1][0], first_0_1deg_s=first, end_delta_deg=turns[-1][1])


def evaluate(path, output, *, reference=None):
    data = samples(path)
    ref = reference or PCReference()
    output = Path(output)
    if Path(path).resolve() in {
        (output / name).resolve() for name in ("predicted.csv", "residuals.csv", "report.json")
    }:
        raise ValueError("输出不能覆盖原轨迹")
    start = data[0]
    name, view = start["character"], start["view"]
    role = ref.catalog.resolve(name)
    cfg = ref.camera(role, view)
    dt = [b["time"] - a["time"] for a, b in zip(data, data[1:], strict=False)]
    errors = []
    gaps = sum(
        int(b["frame"] - a["frame"] - 1)
        for a, b in zip(data, data[1:], strict=False)
        if "frame" in a and "frame" in b
    )
    if gaps:
        errors.append("nonconsecutive_frames")
    if not all("frame" in r for r in data):
        errors.append("no_frame_index")
    if min(dt) < 1e-6 or max(dt) > 0.25:
        errors.append("unusable_dt")
    if any(row.get("focused", 1) == 0 for row in data):
        errors.append("focus_lost")
    if start["source"] != "pc":
        errors.append("not_declared_pc")
    if not start["build"]:
        errors.append("no_build")
    elif start["build"].removeprefix("pc-") != ref.data["source_version"].removeprefix("pc-"):
        errors.append("different_client_build")
    paired = all(all(r.get(k) not in (None, "") for k in COMMANDS) for r in data[1:])
    if not paired:
        errors.append("pose_only")
    if any(abs(r["z"] - start["z"]) > 5 for r in data):
        errors.append("vertical_motion")
    if (
        min(r["camera_pitch"] for r in data) < cfg["PitchLimit"][0]
        or max(r["camera_pitch"] for r in data) > cfg["PitchLimit"][1]
    ):
        errors.append("outside_profile_pitch")
    ground = [r["z"] - r["feet_z"] for r in data if "feet_z" in r]
    speeds = [
        math.hypot(a["x"] - b["x"], a["y"] - b["y"]) / step
        for a, b, step in zip(data[:-1], data[1:], dt, strict=True)
    ]
    lag_pc, lag_mobile = ref.speeds(role, view)
    result = {
        "source": start["source"],
        "trace_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        "reference_version": ref.data["source_version"],
        "kernel_fingerprint": ref.catalog.fingerprint,
        "initial_defaults": [k for k in ("vx", "vy", "yaw_idle") if k not in start],
        "focus_confirmed": all(r.get("focused") == 1 for r in data),
        "build": start["build"],
        "role": role,
        "view": view,
        "frames": len(data),
        "duration_s": data[-1]["time"] - start["time"],
        "flags": errors,
        "frame_gaps": gaps,
        "dt_ms": stats(v * 1000 for v in dt),
        "sample_rate": 1 / statistics.fmean(dt),
        "speed_xy_cm_s": stats(speeds),
        "pitch_deg": stats(r["camera_pitch"] for r in data),
        "origin_above_feet_cm": stats(ground),
        "rotation_lag_diagnostics": None
        if set(errors).intersection({"unusable_dt", "nonconsecutive_frames", "focus_lost"})
        else lag_candidates(
            data, lag_pc, lag_mobile, ref.data["common_camera"]["LagSubSteppingSize"]
        ),
    }
    if not set(errors).intersection({"unusable_dt", "nonconsecutive_frames", "focus_lost"}):
        result["raw_keyboard_segment"] = raw_keyboard_metrics(data)
        if paired:
            result["observed_input_segment"] = command_metrics(data)
            result["no_look_camera_yaw"] = follow_metrics(data)
            result["no_look_control_yaw"] = follow_metrics(data, "control_yaw")
    if paired and not set(errors).intersection(
        {
            "unusable_dt",
            "nonconsecutive_frames",
            "outside_profile_pitch",
            "focus_lost",
            "vertical_motion",
        }
    ):
        from ..motion.trajectory import compare, save_csv

        first_gait = start["gait"] or data[1]["gait"]
        start["gait"] = first_gait
        target = output / "predicted.csv"
        predictions, stats_out = compare(data, ref.env(role, view=view))
        result["open_loop"] = stats_out
        result["predicted_input_segment"] = command_metrics(predictions)
        result["predicted_no_look_yaw"] = follow_metrics(predictions)
        if all("control_yaw" in row and "control_pitch" in row for row in data):
            commands = [
                dict(row, camera_yaw=row["control_yaw"], camera_pitch=row["control_pitch"])
                for row in data
            ]
            if all(
                cfg["PitchLimit"][0] <= r["camera_pitch"] <= cfg["PitchLimit"][1] for r in commands
            ):
                result["control_open_loop"] = compare(commands, ref.env(role, view=view))[1]
        save_csv(target, predictions)
        with (output / "residuals.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            lines = residuals(data, predictions)
            first = next(lines)
            writer = csv.DictWriter(stream, fieldnames=first.keys())
            writer.writeheader()
            writer.writerow(first)
            writer.writerows(lines)
    result["paired_pc_candidate"] = not errors and "open_loop" in result
    output.mkdir(exist_ok=True, parents=True)
    (output / "report.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8"
    )
    return result
