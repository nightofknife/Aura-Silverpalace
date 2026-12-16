"""Repeatable offline demonstrations, with trace exports and per-character checks."""

import csv
import json
import math
import platform
import statistics
import time
from pathlib import Path

from .catalog import Settings, get_catalog
from .engine import MotionEnv
from .trajectory import SCENARIOS, compare, save_csv, timeline

DEMO_ROLES = ("Munin", "Rosy", "Lorin", "Guna", "Lisa", "Morgane")


def summarize(env):
    env.reset()
    first = env.press("W", 1)
    second = env.press("W", 1)
    env.reset()
    continuous = env.press("W", 2)
    if bytes(second) != bytes(continuous):
        raise AssertionError("连续 W 被动作分段改变")
    settling = env.wait(0.5, record=True)
    stop_frame = next((i for i, s in enumerate(settling, 1) if not s.moving), None)
    env.reset()
    env.press("W", 1)
    env.wait(0.2)
    interrupted = env.press("W", 1)
    env.reset()
    side = env.press("D", 12, record=True)
    trigger = next((int(s.frame) for s in side if s.yaw_step), None)
    env.reset()
    env.press("W", 1)
    reverse = env.press("S", 0.75, record=True)
    reversal_frame = next((i for i, s in enumerate(reverse, 1) if s.vx < 0), None)
    return {
        "id": env.character_id,
        "character": env.character,
        "hz": env.hz,
        "run_limit_cm_s": env._config.modes[1].speed,
        "w_1s_cm": first.x,
        "w_2s_cm": second.x,
        "w_1s_pause_200ms_w_1s_cm": interrupted.x,
        "release_drift_cm": settling[-1].x - second.x,
        "stop_frames": stop_frame,
        "reverse_frames": reversal_frame,
        "side_first_turn_frame": trigger,
        "side_yaw_9s_deg": side[env.hz * 9 - 1].camera_yaw,
        "side_yaw_10s_deg": side[env.hz * 10 - 1].camera_yaw,
        "side_x_12s_cm": side[-1].x,
        "side_y_12s_cm": side[-1].y,
        "segmentation_equal": True,
    }


def examples(directory, catalog=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    db = catalog or get_catalog()
    rows, total_frames, comparisons = [], 0, []
    for pid in db.names:
        for rate in (60, 30, 120):
            env = MotionEnv(pid, hz=rate, catalog=db)
            rows.append(summarize(env))
            for case in SCENARIOS.values():
                env.reset()
                trace = list(timeline(env, case["segments"]))
                if env.character in DEMO_ROLES and rate == 60:
                    save_csv(directory / "traces" / f"{env.character}-{case['id']}.csv", trace)
                if not all(
                    math.isfinite(float(v))
                    for s in trace
                    for k, v in s.items()
                    if k not in ("character", "gait", "keys")
                ):
                    raise AssertionError("发现非有限数据")
                playback, metrics = compare(trace, env)
                if len(playback) != len(trace):
                    raise AssertionError("回放帧数异常")
                total_frames += len(trace) - 1
                comparisons.append({k: v["max"] for k, v in metrics.items()})
    with (directory / "summary.csv").open("w", encoding="utf-8-sig", newline="") as file:
        w = csv.DictWriter(file, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    report = {
        "config_sha256": db.fingerprint,
        "profile_count": len(db.names),
        "rates": [30, 60, 120],
        "scenario_count": len(SCENARIOS),
        "rollouts": len(comparisons),
        "physics_frames": total_frames,
        "segmentation_checks": len(rows),
        "self_replay_max_error": {k: max(m[k] for m in comparisons) for k in comparisons[0]},
        "validation_scope": "Synthetic inputs; no measured PC ground truth",
        "model_settings": vars(Settings()),
    }
    if max(report["self_replay_max_error"].values()) > 1e-5:
        raise AssertionError("逐帧回放偏离原仿真轨迹")
    (directory / "checks.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return rows, report


def benchmark(batch_size=256, frames=600, repeats=5, catalog=None):
    """Measures native integration plus the NumPy bridge. No rendering or policy."""
    import numpy as np

    from .training import MotionBatch

    if frames % 6 or frames < 6 or batch_size < 1 or repeats < 1:
        raise ValueError("帧数需要是 6 的正整数倍，实例和轮数需为正数")
    batch = MotionBatch(batch_size, skip=6, catalog=catalog)
    rng = np.random.default_rng(143)
    inputs = rng.uniform(-1, 1, size=(frames // 6, batch_size, 6))
    inputs[:, :, 2:5] = 0
    inputs[::19, :, 2] = 24
    inputs[::19, :, 4] = 2
    inputs[:, :, 5] = rng.integers(0, 3, size=inputs.shape[:2])
    rates = []
    for _ in range(repeats + 1):
        batch.reset()
        begin = time.perf_counter()
        for act in inputs:
            end = batch.step(act)
        dt = time.perf_counter() - begin
        rates.append(frames * batch_size / dt)
        if not np.isfinite(end).all():
            raise AssertionError("批量轨迹不稳定")
    return {
        "machine": platform.machine(),
        "platform": platform.system(),
        "batch_size": batch_size,
        "physics_frames_per_actor": frames,
        "control_hz": 10,
        "physics_hz": 60,
        "repeats": repeats,
        "median_actor_frames_per_second": round(statistics.median(rates[1:])),
        "minimum_actor_frames_per_second": round(min(rates[1:])),
    }
