"""Pure route input while moving, measured terminal camera objectives after arrival."""

from math import dist, isfinite
from .drive_command import Drive
from .drive_look import PITCH_DPS, YAW_DPS
from .forward_actor import ForwardAction, rate
from .forward_follower import ForwardFollower
from .forward_window import aim_error
from .route_actor import RouteActor
from .route_window import RouteWindow
from .route_progress import RouteProgress
from .ground_path import geometry
from .path_follower import GroundObservation, Passage, in_range


class RouteFollower(ForwardFollower):
    def __init__(self, path, *, actor=None, allow_sprint=True, on_arrival=None):
        super().__init__(
            path,
            actor=RouteActor() if actor is None else actor,
            allow_sprint=allow_sprint,
            on_arrival=on_arrival,
        )
        self.window = RouteWindow(self.actor.horizon_m, correct=True)
        self.ground_waits = self.ground_wait_frames = 0

    def retarget(self, path):
        if not super().retarget(path):
            return False
        self.actor.reset()
        self.line = None
        self.waiting_since = None
        return True

    def __call__(self, state, elapsed_ms):
        # At a curb the PC client can finish a short step under its own
        # control. Release immediately and sample, never press through it.
        # An actual fall or unknown control still fails the standard checks.
        support = state.get("support") or {}
        control = state.get("control") or {}
        sample = state.get("sample") or {}
        if (
            self.line is not None
            and not self.arrived
            and state.get("quality") == "ready"
            and support.get("grounded") is False
            and support.get("falling") is False
            and support.get("mode") is None
            and support.get("mode_code") == 6
            and control.get("local_pawn") is True
            and control.get("player_controlled") is True
            and control.get("can_move") is True
            and control.get("can_look") is True
            and (state.get("world") or {}).get("map_id") == "SP_OW_Main"
            and (state.get("velocity") or {}).get("source") == "game"
            and type(sample.get("seq")) is int
            and sample["seq"] > self.last_seq
            and not sample.get("duplicate")
            and not sample.get("reset")
            and isfinite(elapsed_ms)
        ):
            if self.waiting_since is None:
                self.waiting_since = elapsed_ms
                self.ground_waits += 1
            if elapsed_ms - self.waiting_since <= 1200:
                self.last_seq = sample["seq"]
                self.ground_wait_frames += 1
                return Drive(seq=self.last_seq, revision=self.command_revision)
        if self.waiting_since is not None:
            self.actor.reset()
            self.waiting_since = None
        return super().__call__(state, elapsed_ms)

    def _observe(self, p, st, stationary, can_look, t):
        if self.legs is None:
            # Never insert a reverse edge to the origin of an incoming plan.
            # A single target still defines a walk from the current feet.
            anchored = self.path.includes_start and len(self.path.points_cm) > 1
            start = self.path.points_cm[0] if anchored else p
            self.legs, self.straight = geometry(self.path, start)
            self.line = RouteProgress(self.legs)
        self.index = self.line.project(p)
        self.max_deviation = max(self.max_deviation, self.line.error)
        self.peak_surface_error_cm = max(self.peak_surface_error_cm, abs(self.line.error_xyz[2]))
        remaining = self.line.total - self.line.station
        target = self.path.points_cm[-1]
        entered = ()
        if (
            not self.arrived
            and remaining <= self.path.radius_cm
            and in_range(p, target, self.path.radius_cm, self.path.tolerance_z_cm)
        ):
            self.arrived = True
            event = Passage(
                self.path.revision,
                len(self.legs),
                True,
                self.last_seq,
                round(t, 3),
                p,
                round(dist(p[:2], target[:2]), 3),
                round(abs(p[2] - target[2]), 3),
                round(st.speed, 3),
                st.gait,
            )
            self.events.append(event)
            entered = (event,)
        # Interior vertices describe the line. They are never arrival events.
        return GroundObservation(
            st,
            self.last_seq,
            t,
            p,
            stationary,
            self.path.revision,
            self.index + 1,
            target,
            None,
            self.path.radius_cm,
            remaining,
            (1.0, 0.0),
            can_look,
            self.allow_sprint,
            entered,
            self.arrived,
        )

    def _terminal_approach(self, obs):
        return self.line.total - self.line.station <= max(185.0, self.path.radius_cm)

    def _predict(self, obs, aiming):
        self.features = self.window.sample(
            obs, self.legs, self.pitch, progress=self.line, corridor_cm=self.path.corridor_cm
        )
        action = self.actor(self.features)
        gait = "run" if action.gait == "sprint" and not obs.allow_sprint else action.gait
        yaw, pitch = action.look_yaw, action.look_pitch
        # The optional independent camera request is never a network input.
        # It must not move the XY endpoint or redirect W away from the route.
        if self.path.has_aim:
            blend = 0.0
            if self.path.aim_xyz_cm is not None:
                blend = max(0.0, min(1.0, (675.0 - self.window.remaining) / 550.0))
            if aiming or blend:
                e = aim_error(self.path, self.camera, obs.motion.yaw, self.pitch)
                self.window.aim_error = e
                # Specify feedback in degrees/s per degree of error. A faster
                # maximum must not double the last few degrees of correction.
                pitch_target = rate(e[1] * 7.68 / PITCH_DPS)
                if aiming:
                    return ForwardAction("stop", rate(e[0] * 9.12 / YAW_DPS), pitch_target)
                pitch = rate((1.0 - blend) * pitch + blend * pitch_target)
        return ForwardAction(gait, yaw, pitch)

    def report(self, pose, stationary):
        return dict(
            super().report(pose, stationary),
            horizon_m=self.actor.horizon_m,
            tracking="polyline",
            line_length_cm=round(self.line.total, 3),
            progress_cm=round(self.line.station, 3),
            remaining_cm=round(self.line.total - self.line.station, 3),
            ground_waits=self.ground_waits,
            ground_wait_frames=self.ground_wait_frames,
            outside_frames=self.window.outside_frames,
            mean_deviation_cm=round(self.line.error_sum / max(1.0, self.line.mean_weight), 3),
            corrections=self.window.corrections,
            corrected_frames=self.window.corrected_frames,
        )
