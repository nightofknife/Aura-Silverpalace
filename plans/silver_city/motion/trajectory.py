"""Offline input timelines and aligned, per-frame pose evaluation."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from statistics import fmean

from ._native import GAITS, HERE, State
from .engine import MotionEnv, key_axes

SCENARIOS = {s["id"]: s for s in json.loads((HERE / "scenarios.json").read_text(encoding="utf8"))}
POSE = ("x", "y", "z", "character_yaw", "camera_yaw", "camera_pitch")
INPUT = ("forward", "right", "camera_dx", "camera_dy", "look_activity")
FIELDS = ["character", "keys", *INPUT, *(name for name, _ in State._fields_)]


def row(name, state, keys="", forward=0, right=0, dx=0, dy=0, look=0):
    return dict(
        state.as_dict(),
        character=name,
        keys=keys,
        forward=forward,
        right=right,
        camera_dx=dx,
        camera_dy=dy,
        look_activity=look,
        frame=int(state.frame),
        gait=GAITS[int(state.gait)],
    )


def timeline(env: MotionEnv, segments):
    """Emit an initial pose followed by the input and result of each physics frame."""
    yield row(env.character, env.state)
    for keys, seconds, gait, yaw, pitch in segments:
        f, r = key_axes(keys)
        look = 2.0 if yaw or pitch else 0.0
        states = env.step(f, r, yaw, pitch, duration=seconds, gait=gait, record=True)
        for i, s in enumerate(states):
            # Use the same ratio as step(), including a final fractional tick.
            dt = 1 / env.hz
            if i == len(states) - 1 and abs(seconds * env.hz - len(states)) >= 1e-9:
                dt = seconds - i * dt
            yield row(
                env.character, s, keys, f, r, yaw * (dt / seconds), pitch * (dt / seconds), look
            )


def save_csv(path, rows):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        out = csv.DictWriter(stream, fieldnames=FIELDS)
        out.writeheader()
        out.writerows(rows)


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"character", "time", "gait", *POSE, *INPUT}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError("缺少列 " + ", ".join(sorted(missing)))
        rows = []
        for i, record in enumerate(reader, 2):
            entry = {k: record[k] for k in ("character", "gait")}
            for k in ("time", *POSE, *INPUT, "vx", "vy", "yaw_idle"):
                if k in ("vx", "vy", "yaw_idle") and k not in record:
                    continue
                try:
                    value = float(record[k])
                except (ValueError, TypeError):
                    raise ValueError(f"第 {i} 行 {k} 无效") from None
                if not math.isfinite(value):
                    raise ValueError(f"第 {i} 行 {k} 应为有限值")
                entry[k] = value
            rows.append(entry)
    if len(rows) < 2:
        raise ValueError("最少需要初始状态和一个采样帧")
    return rows


def compare(recording, env):
    """Open-loop replay, seeded once. Later measured poses never drive the simulation."""
    first = recording[0]
    s = env.reset(
        first["character"],
        position=[first[k] for k in POSE[:3]],
        character_yaw=first["character_yaw"],
        camera_yaw=first["camera_yaw"],
        camera_pitch=first["camera_pitch"],
        gait=first["gait"],
        velocity=(first.get("vx", 0.0), first.get("vy", 0.0)),
        camera_idle=first.get("yaw_idle", 0.0),
    )
    predicted = [row(env.character, s)]
    errors = {
        "position_cm": [],
        "character_yaw_deg": [],
        "camera_yaw_deg": [],
        "camera_pitch_deg": [],
    }
    prev = first["time"]
    for i, actual in enumerate(recording[1:], 1):
        dt = actual["time"] - prev
        prev = actual["time"]
        if not 1e-6 <= dt <= 0.25:
            raise ValueError(f"第 {i + 2} 行时差应在 [0.000001, 0.25] 秒，实际 {dt}")
        if env.catalog.resolve(actual["character"]) != env.character_id:
            env.switch(actual["character"])
        a = {k: actual[k] for k in INPUT}
        s = env.step_dt(dt, gait=actual["gait"], **a)
        predicted.append(row(env.character, s, "", *a.values()))
        errors["position_cm"].append(math.dist(s.position, [actual[k] for k in POSE[:3]]))
        for key in POSE[3:]:
            err = getattr(s, key) - actual[key]
            errors[key + "_deg"].append(abs((err + 180) % 360 - 180))
    stats = {}
    for key, values in errors.items():
        stats[key] = {
            "mean": fmean(values),
            "max": max(values),
            "end": values[-1],
            "p95": sorted(values)[math.ceil(len(values) * 0.95) - 1],
        }
    return predicted, stats
