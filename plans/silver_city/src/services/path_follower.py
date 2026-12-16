"""Ordered position events and an action-policy adapter for one continuous PC drive."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from math import dist, isfinite
from time import perf_counter
from typing import Callable

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_command import Drive, direction_keys
from .ground_path import GroundPath, Point, geometry
from .ground_response import History, Snapshot, aligned


@dataclass(frozen=True)
class Passage:
    revision: int
    index: int  # one-based
    final: bool
    seq: int
    ms: float
    feet_cm: Point
    error_xy_cm: float
    error_z_cm: float
    speed_cm_s: float
    gait: str


@dataclass(frozen=True)
class GroundObservation:
    """Immutable policy input. Passing a gate and leaving it are both legal while moving."""

    motion: Snapshot
    seq: int
    elapsed_ms: float
    feet_cm: Point
    stationary: bool
    revision: int
    waypoint: int
    target_cm: Point
    next_cm: Point | None
    radius_cm: float
    straight_cm: float
    turn: tuple[float, float]  # cos, sin of the planned bend independent of tracking error
    can_turn: bool
    allow_sprint: bool
    entered: tuple[Passage, ...]
    arrived: bool  # Latched for this route, independent of the final rest position.


def in_range(feet_cm: Point, target_cm: Point, radius_cm: float, tolerance_z_cm: float) -> bool:
    """The region is a cylinder around the target's feet, not a speed or gait predicate."""
    return abs(feet_cm[2] - target_cm[2]) <= tolerance_z_cm and dist(feet_cm[:2], target_cm[:2]) <= radius_cm


class GroundPathFollower:
    """Call on the drive thread. The policy owns all choices of direction, gait and camera.

    A successful hit is only an observation. A supplied on_arrival callback may return
    a newer path for the very same tick, before the policy is called. Only a None
    policy result ends the stream normally.
    """

    def __init__(
        self,
        path: GroundPath,
        *,
        policy: Callable[[GroundObservation], Drive | None] | None = None,
        on_arrival: Callable[[GroundObservation], GroundPath | None] | None = None,
        allow_sprint=False,
        steer_camera=True,
    ):
        if (
            not isinstance(path, GroundPath)
            or type(allow_sprint) is not bool
            or type(steer_camera) is not bool
        ):
            raise ValueError("Expected a GroundPath and boolean options")
        if policy is None:
            from .ground_actor import GroundActor

            policy = GroundActor()
        if not callable(policy) or on_arrival is not None and not callable(on_arrival):
            raise ValueError("Expected synchronous policy and arrival callbacks")
        self.policy = policy
        self.on_arrival = on_arrival
        self.history = History()
        self.allow_sprint = allow_sprint
        self.steer_camera = steer_camera
        self.path = None
        self.last_seq = None
        self.replans = 0
        self.command_revision = -1
        self.samples = self.key_frames = self.axis_frames = self.look_frames = self.interior_stops = 0
        self.has_moved = self.quiet = False
        self.wall_ms = self.max_deviation = 0.0
        self.peak_surface_error_cm = 0.0
        self.events: list[Passage] = []
        self.current: GroundObservation | None = None
        self.retarget(path)

    def retarget(self, path):
        """Accept only newer routes on the control thread. Keep motion and held-key history."""
        if not isinstance(path, GroundPath):
            raise ValueError("Expected a GroundPath")
        if self.path is not None:
            if path.revision <= self.path.revision:
                return False
            self.replans += 1
        self.path = path
        self.index = 0
        self.legs = None
        self.arrived = False
        self.current = None
        self.command_revision += 1
        return True

    def _check(self, state):
        s = state.get("sample") or {}
        c = state.get("control") or {}
        g = state.get("support") or {}
        pose = state.get("pose") or {}
        p = pose.get("feet_xyz_cm")
        v = (state.get("velocity") or {}).get("xyz_cm_s")
        if (
            state.get("quality") != "ready"
            or type(state.get("stationary")) is not bool
            or not isinstance(state.get("command"), dict)
            or (state.get("velocity") or {}).get("source") != "game"
            or s.get("duplicate")
            or s.get("reset")
            or type(s.get("seq")) is not int
            or c.get("can_move") is not True
            or c.get("local_pawn") is not True
            or g.get("grounded") is not True
            or g.get("mode") != "walking"
            or g.get("gait") not in ("walk", "run", "sprint")
            or (state.get("world") or {}).get("map_id") != "SP_OW_Main"
            or not isinstance(p, (list, tuple))
            or len(p) != 3
            or not isinstance(v, (list, tuple))
            or len(v) != 3
            or any(
                type(x) not in (int, float) or not isfinite(x)
                for x in (*p, *v, s.get("ms"), pose.get("yaw"), pose.get("character_yaw"))
            )
        ):
            raise TargetRuntimeError("follow_state_lost", "Need a fresh, controlled ground observation.")
        return tuple(p)

    def _corridor(self, p):
        leg = self.legs[self.index]
        remaining, side, deviation = leg.project(p)
        # An early hit may still be on the incoming leg within the gate.
        if self.index and dist(leg.start[:2], p[:2]) <= self.path.pass_radius_cm:
            deviation = min(deviation, self.legs[self.index - 1].project(p)[2])
        self.max_deviation = max(self.max_deviation, deviation)
        # Height is telemetry and a camera cue in transit. Route preparation
        # selects connected floors. Only the destination uses a Z tolerance.
        expected_z = leg.height_at(remaining) if self.path.allow_grade else leg.target[2]
        self.peak_surface_error_cm = max(self.peak_surface_error_cm, abs(p[2] - expected_z))
        if deviation > self.path.corridor_cm:
            raise TargetRuntimeError(
                "follow_off_path",
                "Left the approved route. Replan from the measured pose.",
                dict(waypoint=self.index + 1, deviation_cm=round(deviation, 3), revision=self.path.revision),
            )
        return remaining, side, deviation

    def _observe(self, p, st, stationary, can_look, t):
        if self.legs is None:
            if not self.path.allow_grade and any(
                abs(q[2] - p[2]) > self.path.tolerance_z_cm for q in self.path.points_cm
            ):
                raise TargetRuntimeError("follow_height_mismatch", "Path does not match this ground height.")
            self.legs, self.straight = geometry(self.path, p)
        first = len(self.events)
        while True:
            left, _, _ = self._corridor(p)
            leg = self.legs[self.index]
            final = self.index == len(self.legs) - 1
            radius = self.path.radius_cm if final else self.path.pass_radius_cm
            hit = (
                in_range(p, leg.target, radius, self.path.tolerance_z_cm)
                if final else dist(p[:2], leg.target[:2]) <= radius
            )
            if self.arrived or not hit:
                if not self.arrived and left < -radius:
                    raise TargetRuntimeError(
                        "follow_waypoint_missed",
                        "Passed outside a required waypoint.",
                        dict(
                            revision=self.path.revision,
                            waypoint=self.index + 1,
                            miss_cm=round(dist(p[:2], leg.target[:2]), 3),
                        ),
                    )
                break
            self.events.append(
                Passage(
                    self.path.revision,
                    self.index + 1,
                    final,
                    self.last_seq,
                    round(t, 3),
                    p,
                    round(dist(p[:2], leg.target[:2]), 3),
                    round(abs(p[2] - leg.target[2]), 3),
                    round(st.speed, 3),
                    st.gait,
                )
            )
            if final:
                self.arrived = True
                break
            self.index += 1
            self.command_revision += 1
        return GroundObservation(
            st,
            self.last_seq,
            t,
            p,
            stationary,
            self.path.revision,
            self.index + 1,
            leg.target,
            None if final else self.legs[self.index + 1].target,
            radius,
            max(0.0, left) + self.straight[self.index],
            (0.0, 0.0) if final else aligned(leg.axis, *self.legs[self.index + 1].axis),
            self.steer_camera and can_look,
            self.allow_sprint,
            tuple(self.events[first:]),
            self.arrived,
        )

    def __call__(self, state, elapsed_ms):
        p = self._check(state)
        seq = state["sample"]["seq"]
        if self.last_seq is not None and seq <= self.last_seq:
            raise TargetRuntimeError("follow_state_lost", "Stale control frame.")
        st = self.history.observe(state)
        if st is None:
            raise TargetRuntimeError("follow_state_lost", "Missing ground velocity.")
        return self.decide(
            st,
            p,
            seq,
            elapsed_ms,
            stationary=state["stationary"],
            can_look=state["control"].get("can_look") is True,
        )

    def decide(
        self, st: Snapshot, p: Point, seq: int, elapsed_ms: float, *, stationary: bool, can_look: bool
    ):
        """Pure policy step shared with the offline simulator. Does not send input."""
        started = perf_counter()
        if self.last_seq is not None and seq <= self.last_seq:
            raise TargetRuntimeError("follow_state_lost", "Stale control frame.")
        self.last_seq = seq
        obs = self._observe(p, st, stationary, can_look, elapsed_ms)
        if self.on_arrival is not None and obs.arrived and obs.entered:
            path = self.on_arrival(obs)
            if path is not None and self.retarget(path):
                obs = self._observe(p, st, stationary, can_look, elapsed_ms)
        self.current = obs
        cmd = self.policy(obs)
        if self.current is not obs:
            raise TargetRuntimeError("follow_policy_invalid", "A policy cannot replace its own observation.")
        if cmd is not None:
            if (
                not isinstance(cmd, Drive)
                or cmd.seq not in (None, self.last_seq)
                or cmd.revision not in (0, self.command_revision)
                or cmd.jump_id is not None
                or cmd.sprint
                and not obs.allow_sprint
                or (cmd.look_yaw or cmd.look_pitch)
                and not obs.can_turn
            ):
                raise TargetRuntimeError("follow_policy_invalid", "Invalid or stale ground action.")
            cmd = replace(cmd, seq=self.last_seq, revision=self.command_revision)
            self.look_frames += bool(cmd.look_yaw)
            if cmd.forward or cmd.right:
                if direction_keys(*cmd.axes):
                    self.key_frames += 1
                else:
                    self.axis_frames += 1
        if self.has_moved and not self.quiet and obs.stationary and not obs.arrived:
            self.interior_stops += 1
        self.has_moved |= st.speed >= 45
        self.quiet = obs.stationary
        self.samples += 1
        self.wall_ms += (perf_counter() - started) * 1000
        return cmd

    def report(self, pose, stationary):
        """Measure coast separately. Never infer passage from a late pose or revoke a measured hit."""
        p = pose["feet_xyz_cm"]
        target = self.path.points_cm[-1]
        return dict(
            route_revision=self.path.revision,
            replans=self.replans,
            command_revision=self.command_revision,
            model=getattr(self.policy, "name", None),
            waypoints=len(self.path.points_cm),
            passed=[asdict(hit) for hit in self.events],
            path_ok=self.arrived,
            position_ok=bool(
                stationary and in_range(p, target, self.path.radius_cm, self.path.tolerance_z_cm)
            ),
            error_xy_cm=round(dist(p[:2], target[:2]), 3),
            error_z_cm=round(abs(p[2] - target[2]), 3),
            peak_deviation_cm=round(self.max_deviation, 3),
            peak_surface_error_cm=round(self.peak_surface_error_cm, 3),
            interior_stops=self.interior_stops,
            samples=self.samples,
            keyboard_frames=self.key_frames,
            axis_frames=self.axis_frames,
            yaw_frames=self.look_frames,
            decision_ms=round(self.wall_ms, 3),
        )
