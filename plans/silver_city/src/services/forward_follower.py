"""Ordered, camera-steered PC routes. Only W and held Shift can be emitted."""

from __future__ import annotations

from math import dist, isfinite

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_command import Drive
from .forward_actor import ForwardActor
from .forward_window import ForwardWindow, aim_error
from .path_follower import GroundPathFollower, in_range


class ForwardFollower(GroundPathFollower):
    """Share the same ordered passage checks for live observations and simulator steps."""

    def __init__(self, path, *, actor=None, allow_sprint=True, on_arrival=None):
        self.actor = ForwardActor() if actor is None else actor
        self.window = ForwardWindow()
        self.pitch = 0.0
        self.camera = None
        self.features = self.action = None
        self.samples_by_gait = {}
        self.release = None
        self.finished = None
        self.aim_frames = 0
        self.pitch_frames = 0
        super().__init__(
            path, policy=self._act, allow_sprint=allow_sprint, steer_camera=True, on_arrival=on_arrival
        )

    def retarget(self, path):
        if not super().retarget(path):
            return False
        self.release = self.finished = None
        self.aim_frames = 0
        self.best_aim = float("inf")
        self.aim_progress_ms = None
        return True

    def __call__(self, state, elapsed_ms):
        if (state.get("control") or {}).get("can_look") is not True:
            raise TargetRuntimeError("drive_look_blocked", "The forward policy requires camera control.")
        self.pitch = (state.get("pose") or {}).get("pitch")
        if type(self.pitch) not in (int, float) or not isfinite(self.pitch):
            raise TargetRuntimeError("follow_state_lost", "No usable camera pitch.")
        self.camera = state["pose"].get("camera_xyz_cm")
        return super().__call__(state, elapsed_ms)

    def _predict(self, obs, aiming):
        self.features = self.window.encode(
            obs, self.legs, pitch=self.pitch, camera=self.camera, path=self.path, aim_only=aiming
        )
        return self.actor(self.features, allow_sprint=obs.allow_sprint)

    def _terminal_approach(self, obs):
        return obs.next_cm is None

    def _braking(self):
        return self.action.gait == "stop"

    def _release_radius(self, obs):
        return max(185.0, obs.radius_cm)

    def _act(self, obs):
        st = obs.motion
        goal = self.path.points_cm[-1]
        remaining = dist(goal[:2], obs.feet_cm[:2])
        final = self._terminal_approach(obs)
        aiming = bool(self.path.has_aim and obs.arrived and obs.stationary)
        self.action = self._predict(obs, aiming)
        self.samples_by_gait[self.action.gait] = self.samples_by_gait.get(self.action.gait, 0) + 1
        cmd = self.action.drive()
        if (
            final
            and self.release is None
            and (
                obs.arrived
                or (self._braking() and st.forward > 0 and remaining <= self._release_radius(obs))
            )
        ):
            self.release = dict(
                ms=round(obs.elapsed_ms, 3),
                distance_cm=round(remaining, 3),
                speed_cm_s=round(st.speed, 3),
                gait=st.gait,
                requested=self.action.gait,
            )
        if self.release is not None:
            # Never issue a fresh stride while the previous one is coasting.
            # Keep observing in order to measure first passage and settled error separately.
            if obs.stationary and obs.elapsed_ms - self.release["ms"] >= 180:
                if not obs.arrived or not in_range(
                    obs.feet_cm, goal, self.path.radius_cm, self.path.tolerance_z_cm
                ):
                    self.finished = "outside"
                    return None
                if not self.path.has_aim:
                    self.finished = "settled"
                    return None
                magnitude = max(map(abs, self.window.aim_error))
                if magnitude <= 1.0:
                    self.aim_frames += 1
                    if self.aim_frames >= 3:
                        self.finished = "aimed"
                        return None
                else:
                    self.aim_frames = 0
                    if magnitude < self.best_aim - 0.1:
                        self.best_aim = magnitude
                        self.aim_progress_ms = obs.elapsed_ms
                    elif self.aim_progress_ms is not None and obs.elapsed_ms - self.aim_progress_ms > 1250:
                        self.finished = "aim_stalled"
                        return None
                # A single absolute angle never authorizes a correction on the
                # other axis. A world-space look point needs both axes.
                point = self.path.aim_xyz_cm is not None
                cmd = Drive(
                    look_yaw=cmd.look_yaw if point or self.path.end_yaw is not None else 0.0,
                    look_pitch=cmd.look_pitch if point or self.path.end_pitch is not None else 0.0,
                )
            else:
                self.aim_frames = 0
                cmd = Drive()
        self.pitch_frames += bool(cmd.look_pitch)
        return cmd

    def report(self, pose, stationary):
        r = super().report(pose, stationary)
        aim = self.path.has_aim
        camera = pose.get("camera_xyz_cm")
        error = aim_error(self.path, camera, pose["yaw"], pose["pitch"]) if aim else None
        return dict(
            r,
            model=self.actor.name,
            terminal_status=self.finished or "timeout",
            actions=self.samples_by_gait,
            release=self.release,
            pitch_frames=self.pitch_frames,
            aim_error_deg=error,
            aim_ok=(
                bool(error and self.finished == "aimed" and max(map(abs, error)) <= 1 and r["position_ok"])
                if aim
                else None
            ),
        )
