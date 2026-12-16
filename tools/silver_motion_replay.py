"""Replay an existing movement receipt. Does not open a game session or send input."""
from __future__ import annotations

import argparse
import json
from math import isfinite
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.camera_controller import Pose
from plans.silver_city.src.services.motion_state import MotionEstimator
from plans.aura_base.src.platform.contracts import TargetRuntimeError


def _finite(n):
    return type(n) in (float, int) and -1e12 <= n <= 1e12 and isfinite(n)


def replay(receipt):
    """Produce one partial state per row. Keeping nulls is part of the contract."""
    if not isinstance(receipt, dict):
        raise ValueError("Expected a JSON movement receipt.")
    if "run" in receipt:
        receipt = receipt["run"]["detail"]["final_result"]["user_data"]["movement"]
    rows = receipt.get("trace")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a non-empty movement trace. Enable include_samples.")
    frame = receipt.get("coordinate_frame", "world")
    if frame not in ("world", "relative_world_axes"):
        raise ValueError("Unknown coordinate frame.")
    axes = receipt["axes"]
    if not all(_finite(axes[k]) and abs(axes[k]) <= 1 for k in ("right", "forward")):
        raise ValueError("Invalid input axes.")
    if not _finite(receipt["input_ms"]) or receipt["input_ms"] < 0:
        raise ValueError("Invalid release time.")
    estimator = MotionEstimator("replay", frame)
    for row in rows:
        ms, read = row["ms"], row["read_ms"]
        if not _finite(ms) or not _finite(read) or read < 0:
            raise ValueError("Invalid sample time.")
        try:
            pose = Pose(row["pitch"], row["yaw"], tuple(row["character_xyz_cm"]),
                        row["character_yaw"], tuple(row["feet_xyz_cm"]))
        except (KeyError, TypeError, TargetRuntimeError):
            pose = None
        command = {"forward": axes["forward"], "right": axes["right"],
                   "direction_active": bool(axes["right"] or axes["forward"]) and 0 <= ms < receipt["input_ms"],
                   "gait_at_start": receipt["applied_gait"], "sprint_requested": "left_shift" in receipt["keys"],
                   "jump_requested": "space" in receipt["keys"]}
        yield estimator.update(pose, ms, read, command=command)


def main():
    parser = argparse.ArgumentParser(description="离线回放白银之城移动回执，输出每个采样时刻的状态。")
    parser.add_argument("receipt", type=Path, help="带 trace 的移动回执或完整 CLI JSON")
    args = parser.parse_args()
    try:
        data = json.loads(args.receipt.read_text(encoding="utf-8-sig"))
        frames = list(replay(data))
        print(json.dumps(frames, allow_nan=False, ensure_ascii=False, indent=2))
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
