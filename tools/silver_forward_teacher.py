"""Offline imitation targets for the PC forward network. No project input device imports."""

from __future__ import annotations
import numpy as np

from plans.silver_city.src.services.drive_look import LEGACY_PITCH_DPS, LEGACY_YAW_DPS, PITCH_DPS, YAW_DPS
from plans.silver_city.src.services.forward_actor import FEATURES, ForwardAction, GAITS, rate


def targets(x, *, walk_release_cm=96.0):
    v = dict(zip(FEATURES, x.T, strict=True))
    near, mid, far = (v[k] * 45 for k in ("near", "middle", "far"))
    walk, shift, held, aiming = (v[n] > 0.5 for n in ("walking", "shift", "held", "aim_only"))
    speed = v["speed"] * 700
    d = v["dist"] * 500
    room = v["sprint_room"] * 2000
    sprinting = v["sprinting"] > 0.5
    age = v["input_time"] * 1.2
    turn = v["turn_3"] * 90
    lateral = abs(v["off_path"]) * 120
    stop = (
        aiming
        | (d <= np.where(held, walk_release_cm, 35))
        | (~held & (abs(near) > 8))
        | (~held & (speed > 5) & (d < 155))
    )
    # Soft exits should stay in run. If the cap stays high after releasing
    # Shift, preserve enough room to actually change gait before a tight bend.
    lingering = ~shift & sprinting & (speed > 545) & (age > 0.16)
    slow = (
        (d < 310)
        | (turn > 52)
        | (abs(mid) > 35)
        | (lateral > 53)
        | (lingering & ((room < 285) | (turn > 41) | (abs(mid) > 21)))
        | (walk & ((v["gait_time"] < 0.25) | (turn > 37) | (abs(mid) > 22) | (lateral > 36) | (d < 430)))
    )
    # A longer hold may persist until walk is selected. Before moderate
    # bends prefer a shorter effort followed by a rolling exit. This timing
    # is a training prior, not a claim about a game's exact latch threshold.
    effort = (v["run_exit"] < 0.5) | (age < 0.88) | (room > 1820)
    launch = (room > 935) & (speed > 330) & ~walk & ~sprinting & (age > 0.41)
    sprint = (
        (v["can_sprint"] > 0.5)
        & np.where(shift, (room > 475) & effort, launch)
        & (abs(mid) < np.where(shift, 25, 11.5))
        & (abs(near) < np.where(shift, 19, 11))
    )
    gait = np.where(stop, 0, np.where(slow, 1, np.where(sprint, 3, 2)))
    # Speed-dependent look-ahead and damping of the delayed camera angle.
    turn_error = np.where(~held, near, np.where(walk, near, np.where(shift, far, mid)))
    command = turn_error * np.where(~held, 0.11, np.where(walk, 0.053, 0.061)) - 0.13 * v["yaw_rate"]
    run_angle = 0.95 * mid + 0.15 * far - 0.1 * near
    command = np.where(held & ~walk & ~shift & ~sprinting, 0.084 * run_angle - 0.1 * v["yaw_rate"], command)
    command = np.where(aiming, v["aim_yaw"] * 45 * 0.193 - 0.35 * v["yaw_rate"], command)
    # Keep the old small-error feedback in degrees. Apply the new saturation
    # after conversion so a large turn can use the entire faster range.
    yaw = np.clip(command * (LEGACY_YAW_DPS / YAW_DPS), -1, 1)
    # Learn to pitch with the grade while looking further than one individual stair.
    grade = 0.20 * v["slope_near"] + 0.46 * v["slope_middle"] + 0.34 * v["slope_far"]
    delta = np.clip(-11.0 + grade * 45, -38, 24) - v["pitch"] * 45
    e = (1 - v["aim_weight"]) * delta + v["aim_weight"] * v["aim_pitch"] * 45
    pitch = np.clip((0.26 * e - 0.24 * v["pitch_rate"]) * (LEGACY_PITCH_DPS / PITCH_DPS), -1, 1)
    return gait.astype("int64"), yaw.astype("float32"), pitch.astype("float32")


class Teacher:
    name = "teacher"

    def __call__(self, x, *, allow_sprint):
        gait, yaw, pitch = targets(x[None])
        return ForwardAction(GAITS[int(gait[0])], rate(yaw[0]), rate(pitch[0]))
