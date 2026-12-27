"""Causal motion inference shared by live observations and receipt replay."""
from __future__ import annotations

from collections import deque
from math import cos, dist, hypot, radians, sin

from .camera_controller import Pose, wrap
from .movement_samples import Sample, stationary


def _velocity(history, native):
    last = history[-1]
    candidates = [s for s in history if .07 <= last.time - s.time <= .20]
    first = min(candidates, key=lambda s: abs(last.time - s.time - .10), default=None)
    dt = last.time - first.time if first else None
    estimate = [(b-a) / dt for a, b in zip(first.xyz, last.xyz)] if first else None
    v = native if native is not None else estimate
    if v is None:
        return None
    theta = radians(last.pose.yaw)
    result = {
        "source": "game" if native is not None else "feet_delta",
        "baseline_ms": round(dt * 1000, 3) if dt else None,
        "xyz_cm_s": [round(n, 3) for n in v], "xy_cm_s": round(hypot(*v[:2]), 3),
        # Walking on stairs can change world Z while native velocity.z stays zero.
        # Keep all components of observed displacement on the same baseline.
        "feet_xy_cm_s": round(hypot(*estimate[:2]), 3) if estimate else None,
        "feet_z_cm_s": round(estimate[2], 3) if estimate else None,
        "feet_3d_cm_s": round(hypot(*estimate), 3) if estimate else None,
        "forward_cm_s": round(v[0]*cos(theta) + v[1]*sin(theta), 3),
        "right_cm_s": round(v[1]*cos(theta) - v[0]*sin(theta), 3),
        "camera_yaw_deg_s": round(wrap(last.pose.yaw - first.pose.yaw) / dt, 3) if dt else None,
        "character_yaw_deg_s": round(wrap(last.pose.character_yaw - first.pose.character_yaw) / dt, 3) if dt else None,
    }
    if native is not None:
        result["feet_delta_cm_s"] = [round(n, 3) for n in estimate] if estimate else None
    return result


def ground_speed_profile(max_walk_speed, max_speed):
    """Calibrated PC 1.0.0.26 limits, independent of the actual velocity."""
    caps = max_walk_speed, max_speed
    # Three sustained Shift trials on the same player gave 701.00323486328.
    if all(v is not None and abs(v-701.003) < .001 for v in caps):
        return "sprint"
    return {(150., 150.): "walk", (450., 450.): "run"}.get(caps)


def _support(raw, age):
    if not any(k in raw for k in ("mode", "grounded", "walking", "falling", "swimming", "flying")):
        return None
    modes = [k for k in ("falling", "swimming", "flying", "walking") if raw.get(k) is True]
    grounded = raw.get("grounded")
    if (len(modes) > 1 or (grounded and any(k in modes for k in ("falling", "flying", "swimming")))
            or (grounded is False and "walking" in modes)):
        grounded, modes = None, []
    gait = source = None
    if (grounded and modes == ["walking"] and raw.get("aligned") is True
            and raw.get("level") == "SP_OW_Main" and raw.get("local_pawn") is True
            and raw.get("player_controlled") is True):
        wc, cap = raw.get("max_walk_speed"), raw.get("max_speed")
        gait = ground_speed_profile(wc, cap)
        if gait is not None:
            source = "movement_limits"
        elif wc == cap == 500 and raw.get("walk_selected") is False:
            # PC .36 also reported this ground limit after combat. Require
            # the same snapshot to exclude selected walk. Never infer from
            # actual speed, or reinterpret old recordings missing this flag.
            gait, source = "run", "walk_mode"
        elif (raw.get("walk_selected") is True and type(wc) in (int, float)
              and wc == cap and 0 < wc < 150):
            # The stair transition can temporarily reduce both caps to
            # 97.5. Require an explicit, same-frame mode observation.
            gait, source = "walk", "walk_mode"
    return {"source": "game", "age_ms": age, "grounded": grounded,
            "mode": modes[0] if modes else None, "mode_code": raw.get("mode"),
            "custom_code": raw.get("custom_mode"), "falling": raw.get("falling"),
            "max_walk_speed_cm_s": raw.get("max_walk_speed"), "max_speed_cm_s": raw.get("max_speed"),
            "gait": gait, "gait_source": source,
            "sprinting": None, "base_id": None}


def _control(raw, age):
    if not raw:
        return None
    combat = raw.get("in_combat") is True
    blocked = combat or raw.get("paused") is True or raw.get("player_controlled") is False or raw.get("local_pawn") is False
    available = raw.get("paused") is False and raw.get("player_controlled") is True
    world = not blocked and available and raw.get("level") == "SP_OW_Main" and raw.get("cursor_visible") is False

    def allowed(ignored):
        if blocked or raw.get(ignored) is True:
            return False
        return True if world and raw.get(ignored) is False else None

    return {"source": "game", "age_ms": age,
            "context": "combat" if combat else "world" if world else "unknown",
            "cursor_visible": raw.get("cursor_visible"),
            "can_move": allowed("move_ignored"), "can_look": allowed("look_ignored"),
            "can_jump": False if blocked else raw.get("can_jump"), "can_sprint": None,
            "paused": raw.get("paused"), "player_controlled": raw.get("player_controlled"),
            "local_pawn": raw.get("local_pawn"),
            "move_ignored": raw.get("move_ignored"), "look_ignored": raw.get("look_ignored")}


class MotionEstimator:
    """One chronological stream. Derivatives never span a reset."""

    def __init__(self, source="live", coordinate_frame="world"):
        self.source = source
        self.frame = coordinate_frame
        self.history = deque(maxlen=128)
        self.epoch = 0
        self.seq = 0
        self.level = self.game_time = self.generation = None

    def update(self, pose: Pose | None, ms, read_ms, *, raw=None, command=None, reset=None, error=None,
               generation=None):
        raw = raw or {}
        center_delta = raw.get("center_delta_cm")
        feet_delta = raw.get("feet_delta_cm")
        age = round(read_ms / 2, 3)
        sample_time = ms / 1000
        level = raw.get("level")
        game_time = raw.get("clock_s")
        history = self.history
        invalid = pose is None or pose.feet is None or read_ms > 300
        if invalid:
            reset = reset or ("slow_read" if read_ms > 300 else "missing_pose")
        elif "center" in raw and dist(raw["center"], pose.location) > 3:
            reset, invalid = "actor_mismatch", True
        elif reset is None:
            if generation is not None and self.generation is not None and generation != self.generation:
                reset = "binding_changed"
            elif history and level != self.level:
                reset = "map_changed"
            elif game_time is not None and self.game_time is not None and game_time < self.game_time:
                reset = "clock_reset"
            elif history:
                dt = sample_time - history[-1].time
                if dt <= 0:
                    reset = "clock_reset"
                elif dt > .15:
                    reset = "sample_gap"
                elif dist(history[-1].xyz, pose.feet) > 100 + 3000 * dt:
                    reset = "position_jump"

        duplicate = game_time is not None and game_time == self.game_time and reset in (None, "sample_gap")
        if duplicate and history and sample_time - history[-1].time >= .15:
            reset = "clock_frozen"
        if reset:
            self.epoch += 1
            history.clear()
        self.level = level if not invalid else None
        self.game_time = game_time if not invalid else None
        self.generation = generation
        if invalid:
            raw = {}
        elif "center" not in raw:
            # Never pair body-specific flags with an unverified player object.
            raw = {k: v for k, v in raw.items() if k in ("paused", "level", "clock_s", "in_combat")}
        blocked_clock = duplicate or raw.get("paused") is True
        if not invalid and not blocked_clock:
            history.append(Sample(sample_time, pose, read_ms))
        if raw.get("paused") is True:
            history.clear()
        velocity = _velocity(history, raw.get("velocity")) if history and not blocked_clock else None
        support = _support(raw, age)
        trend = "unknown"
        if velocity:
            vz = velocity["xyz_cm_s"][2]
            if support and support["grounded"] is True and velocity["feet_z_cm_s"] is not None:
                vz = velocity["feet_z_cm_s"]
            trend = "rising" if vz > 25 else "falling" if vz < -25 else "level"
        quiet = None
        if not blocked_clock and len(history) >= 4 and history[-1].time - history[0].time >= .2:
            quiet = stationary(history, history[0].time)
            if velocity and hypot(*velocity["xyz_cm_s"]) > 3:
                quiet = False
        if support and support["falling"] is True and not blocked_clock:
            # Take-off has a short phase with no measured displacement yet.
            quiet = False
        control = _control(raw, age)
        world = ({"source": "game", "age_ms": age, "map_id": raw["level"], "instance_id": None,
                  "surface_id": None, "floor_id": None, "in_combat": raw.get("in_combat")}
                 if raw.get("level") else None)
        quality = "invalid" if invalid else "partial"
        if (not reset and self.source == "live" and read_ms <= 150 and velocity and quiet is not None
                and support and support["grounded"] is not None and control and control["can_move"] is not None
                and control["context"] == "world" and world):
            quality = "ready"
        sample = {"source": self.source, "seq": self.seq, "epoch": self.epoch,
                  "ms": round(ms, 3), "read_ms": round(read_ms, 3),
                  "coordinate_frame": self.frame, "game_tick": None, "reset": reset}
        if self.source == "live":
            sample.update(game_time_s=raw.get("clock_s"), generation=generation,
                          duplicate=bool(duplicate), error=error,
                          center_source=None if invalid else "player" if raw.get("aligned") else "role",
                          center_delta_cm=center_delta, feet_delta_cm=feet_delta)
        self.seq += 1
        current_pose = None if invalid else pose.summary()
        if current_pose is not None and raw.get("camera_xyz_cm") is not None:
            current_pose["camera_xyz_cm"] = list(raw["camera_xyz_cm"])
        return {
            "schema": "silver_motion.v1", "sample": sample,
            "pose": current_pose, "command": command,
            "velocity": velocity, "stationary": quiet, "vertical_trend": trend, "support": support,
            "control": control, "stamina": None, "world": world, "progress": None, "quality": quality,
        }
