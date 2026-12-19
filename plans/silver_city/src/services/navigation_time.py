"""Run the PC route actor on candidate walks without accessing the game or its inputs."""

from __future__ import annotations

from collections import OrderedDict
from copy import copy
from math import atan2, ceil, cos, degrees, dist, hypot, radians, sin

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .device_navigation import at_trigger, _stand_back
from .drive_look import PROFILE, PITCH_DPS, YAW_DPS
from .ground_path import GroundPath, geometry, wrap
from .route_actor import RouteActor
from .route_follower import RouteFollower
from .route_progress import RouteProgress
from .route_rollouts import checked_result, submit_walks


def _aim_seconds(feet, yaw, pitch, device):
    """Approximate acquiring a hook after approach. A usable prompt still wins immediately in play."""
    if not device or device["kind"] not in ("SMHook", "SMFP"):
        return 0.0
    x, y, z = device["aim_xyz_cm"]
    dx, dy = x - feet[0] + 260 * cos(radians(yaw)), y - feet[1] + 260 * sin(radians(yaw))
    az = degrees(atan2(dy, dx))
    el = degrees(atan2(z - feet[2] - 194, hypot(dx, dy)))
    return max(abs(wrap(az - yaw)) / YAW_DPS, abs(el - pitch) / PITCH_DPS)


def _path(walk):
    path = GroundPath(
        walk["points"],
        allow_grade=True,
        includes_start=True,
        heights_cm=tuple(tuple(row) for row in walk["heights"]),
        radius_cm=walk["radius"],
        tolerance_z_cm=walk["tolerance"],
        corridor_cm=max(120, walk["radius"]),
    )
    action = walk.get("device")
    if action and action["kind"] == "SMRapidAscent" and path.heights_cm:
        return _stand_back(path, action)
    return path


class MotionScorer:
    """Isolated inference state. One instance per serialized navigation worker.

    The cache contains predictions, never permissions, links or measured player state.
    The worker still checks the trace against the current walk mesh for every selection.
    """

    def __init__(self, actor=None, *, character="Munin", pool=None):
        from ...pc_motion.look import CommandEnv

        self.actor = copy(actor) if actor is not None else RouteActor()
        if not isinstance(self.actor, RouteActor) or self.actor.look_profile != PROFILE:
            raise ValueError("Expected the PC XYZ route actor with v2 look rates")
        self.actor.reset()
        self.env = CommandEnv(character, hz=60, control_hz=20, response="lagged")
        self.character = character
        self.cache = OrderedDict()
        self.pool = pool

    def evaluate(self, walks, *, check=None):
        results = []
        hits = 0
        batch = []
        jobs = {}
        for walk in walks:
            try:
                path = _path(walk)
                pose = walk["pose"]
                key = (path, tuple(pose), str(walk.get("device")))
                batch.append(key)
                if key not in self.cache:
                    jobs[key] = (path, pose, walk.get("device"))
            except (ValueError, TargetRuntimeError) as exc:
                batch.append(dict(status="invalid_walk", reason=getattr(exc, "code", str(exc))))
        try:
            futures = submit_walks(self.pool, jobs)
        except (OSError, RuntimeError):
            self.pool = None
            futures = {}
        # Resolve in the original order, so ties, probes and LRU hits do not
        # depend on worker scheduling. A failed worker can only cost time.
        for i, key in enumerate(batch):
            if isinstance(key, dict):
                results.append(key)
                continue
            try:
                if key in self.cache:
                    hits += 1
                    self.cache.move_to_end(key)
                else:
                    prediction = None
                    if key in futures:
                        try:
                            prediction = futures[key].result(timeout=15)
                        except (OSError, RuntimeError):
                            self.pool = None
                    if prediction is None:
                        result = self._roll(key[0], key[1], walks[i].get("device"), index=i, check=check)
                    else:
                        result = checked_result(prediction, i, check)
                    if result["status"] == "blocked":
                        # A collision can depend on request-scoped closures.
                        results.append(result)
                        continue
                    self.cache[key] = result
                    if len(self.cache) > 96:
                        self.cache.popitem(last=False)
                results.append(self.cache[key])
            except (ValueError, TargetRuntimeError) as exc:
                results.append(dict(status="invalid_walk", reason=getattr(exc, "code", str(exc))))
        return dict(
            results=results,
            cached=hits,
            actor=self.actor.name,
            simulator=self.env.version,
            character=self.character,
        )

    def replay(self, path, pose, action=None, *, intervals=(0.05,)):
        """Independent clock replay of a frozen walk. Never consult the planning cache."""
        if not intervals or not all(0.01 <= dt <= 0.15 for dt in intervals):
            raise ValueError("Invalid control intervals")
        return self._roll(path, pose, action, intervals=intervals)

    def _roll(self, path, pose, action, *, index=0, check=None, intervals=(0.05,), probes=None):
        from ...motion import GAITS

        yaw, pitch, body, vx, vy, gait = pose
        start, target = path.points_cm[0], path.points_cm[-1]
        if len(path.points_cm) == 1:
            return dict(
                status="reached", seconds=_aim_seconds(start, yaw, pitch, action), trace=[], peak_cm=0.0, ticks=0
            )
        self.actor.reset()
        controller = RouteFollower(path, actor=self.actor)
        # Height follows the sampled floor, never a global closest-point query across levels.
        progress = RouteProgress(geometry(path, start)[0])
        state = self.env.reset(
            position=start, camera_yaw=yaw, camera_pitch=pitch, character_yaw=body, velocity=(vx, vy), gait=gait
        )
        active, shift = bool(vx or vy), gait == "Sprint"
        still = 0.0 if active else 0.3
        trace = []
        previous = start
        stalled = checked = 0
        elapsed = 0.0
        # Stop a prediction which cannot advance; never issue a compensating movement.
        limit = ceil((progress.total / 100 + 8) / min(intervals))
        status = "timeout"
        for tick in range(limit):
            point = (state.x, state.y, start[2])
            progress.project(point)
            feet = (state.x, state.y, start[2] - progress.error_xyz[2])
            if dist(feet[:2], previous[:2]) > 0.05:
                trace.extend((round(state.x, 3), round(state.y, 3), round(feet[2], 3)))
                previous = feet
                if (check or probes is not None) and len(trace) - checked >= 3 * 96 and progress.total - progress.station > 1200:
                    if probes is not None:
                        probes.append((tick, len(trace)))
                    elif not check(index, trace[checked:]):
                        return dict(status="blocked", ticks=tick)
                    checked = len(trace)
            if action and progress.total - progress.station <= max(500, action.get("trigger_radius_cm", 0)):
                if at_trigger(feet, action):
                    status = "reached"
                    break
            g = GAITS[int(state.gait)].lower()
            obs = controller.history.advance(
                elapsed, state.camera_yaw, state.character_yaw, (state.vx, state.vy), g, float(active), 0.0, shift
            )
            controller.pitch = state.camera_pitch
            cmd = controller.decide(obs, feet, tick, elapsed, stationary=still > 0.2, can_look=True)
            if cmd is None:
                status = "reached" if controller.finished == "settled" else "miss"
                break
            active, shift = bool(cmd.forward), cmd.sprint
            desired = ("sprint" if shift else cmd.gait) if active else "stop"
            dt = intervals[tick % len(intervals)]
            state = self.env.drive(desired, cmd.look_yaw, cmd.look_pitch, dt=dt)
            elapsed += dt * 1000
            still = still + dt if state.speed < 2 else 0.0
            stalled = stalled + 1 if still > 0.2 and not (cmd.look_yaw or cmd.look_pitch) else 0
            if stalled >= 20:
                status = "miss"
                break
        aim = _aim_seconds(feet, state.camera_yaw, state.camera_pitch, action)
        return dict(
            status=status,
            seconds=round(elapsed / 1000 + aim, 5),
            aim_s=round(aim, 5),
            trace=trace,
            peak_cm=round(controller.max_deviation, 2),
            ticks=tick,
            end_error_cm=round(dist(feet[:2], target[:2]), 2),
        )
