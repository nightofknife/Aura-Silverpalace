"""Local same-surface ground control. The route planner owns terrain and reachability."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, cos, degrees, dist, hypot, pi, radians, sin
from time import perf_counter

import numpy as np

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_command import Drive
from .ground_response import GroundResponse, History, aligned, local, unit

GROUND_ARRIVAL_Z_CM = 40.0


@dataclass(frozen=True)
class GroundGoal:
    """One unobstructed, already validated local destination, in world centimetres."""

    feet_cm: tuple[float, float, float]
    revision: int = 0
    radius_cm: float = 35.0
    tolerance_z_cm: float = GROUND_ARRIVAL_Z_CM

    def __post_init__(self):
        if (
            not isinstance(self.feet_cm, (list, tuple))
            or len(self.feet_cm) != 3
            or any(type(v) not in (int, float) or not -1e9 < v < 1e9 for v in self.feet_cm)
            or type(self.revision) is not int
            or not 0 <= self.revision < 2**53
            or type(self.radius_cm) not in (int, float)
            or not 1 <= self.radius_cm <= 250
            or type(self.tolerance_z_cm) not in (int, float)
            or not 1 <= self.tolerance_z_cm <= 150
        ):
            raise ValueError("Invalid local ground goal")
        object.__setattr__(self, "feet_cm", tuple(self.feet_cm))


def _axis(theta):
    # Keep cardinal directions on the game's keyboard path when close enough.
    snapped = round(theta / (pi / 4)) * (pi / 4)
    if abs(snapped - theta) < radians(5):
        theta = snapped
    return tuple(0.0 if abs(x) < 1e-8 else x for x in (cos(theta), sin(theta)))


# One 20 Hz walking input from rest, followed by release. The game plays
# different start animations on either side of a 135-degree left turn.
# Rows are character yaw minus input yaw, forward cm, right cm. Never
# interpolate through the discontinuity. See docs/research/neural-movement.md.
_LONG_START = ((-180.0, 141.0, 0.0), (-162.0, 140.0, 8.0), (-135.0, 135.0, 20.0))
_SHORT_START = (
    (-135.0, 104.0, -12.0),
    (-90.0, 108.0, -9.0),
    (0.0, 112.0, 0.0),
    (90.0, 109.0, 10.0),
    (140.0, 104.0, 17.0),
    (166.0, 108.0, -6.0),
    (180.0, 108.0, 0.0),
)


def _walking_step(st, direction, distance, radius):
    """Estimate an isolated stride. A smaller axis does not shorten this animation."""
    target = atan2(direction[1], direction[0])
    heading = atan2(st.heading[1], st.heading[0])
    choices = []
    # For near reversals the two ways to start can be just a degree
    # apart. Check the footprint of the step against the goal disk.
    for half_degrees in range(-46, 47):
        bias = half_degrees / 2
        angle = target + radians(bias)
        diff = (degrees(heading - angle) + 180) % 360 - 180
        if abs(diff + 135) < 1 or abs(diff) > 179:
            continue
        table = _LONG_START if diff < -135 else _SHORT_START
        knots, forward, right = zip(*table)
        along = float(np.interp(diff, knots, forward))
        side = float(np.interp(diff, knots, right))
        error = hypot(distance * cos(radians(bias)) - along, -distance * sin(radians(bias)) - side)
        choices.append((error > radius, error + 0.1 * abs(bias), error, bias, angle))
    outside, _, error, bias, angle = min(choices)
    return (None if outside else angle), {"bias_deg": bias, "estimated_error_cm": round(error, 3)}


class GroundPilot:
    """A callback for drive_character. Retarget on the control thread before the next tick."""

    def __init__(self, goal, *, model=None, allow_sprint=False):
        if type(allow_sprint) is not bool:
            raise ValueError("allow_sprint must be boolean")
        self.model = model if model is not None else GroundResponse()
        self.history = History()
        self.goal = None
        self.allow_sprint = allow_sprint
        self.samples = self.inferences = self.reroutes = 0
        self.inference_ms = 0.0
        self.last = {}
        self.retarget(goal)

    def retarget(self, goal):
        if not isinstance(goal, GroundGoal):
            raise ValueError("Expected a GroundGoal")
        if self.goal is not None:
            if goal.revision <= self.goal.revision:
                return False
            self.reroutes += 1
        self.goal = goal
        self.start = self.plan_axis = self.brake_ms = None
        self.slow = False
        self.sprint_done = False
        self.peak_past_goal = self.peak_side = 0.0
        self.corrections = 0
        self.phase = "approach"
        self.release = None
        self.turn_gate = None
        self.braking_sprint = False
        self.walk_scale = 1.0
        self.step = None
        self.leg_ms = None
        self.progress = None
        return True

    def _command(self, state, **args):
        return Drive(**args, revision=self.goal.revision, seq=state["sample"]["seq"])

    def _check_progress(self, st, elapsed_ms, distance):
        # A vehicle can keep the character sliding sideways by several cm
        # without reducing the distance to the goal. Allow time to reverse.
        if not (st.forward or st.right) or elapsed_ms - self.leg_ms < 350:
            self.progress = None
        elif self.progress is None or distance <= self.progress[1] - 8:
            self.progress = elapsed_ms, distance
        elif elapsed_ms - self.progress[0] >= 1000:
            self.phase = "blocked"
            raise TargetRuntimeError(
                "movement_stalled",
                "No progress toward the local goal.",
                {"revision": self.goal.revision, "remaining_cm": round(distance, 2)},
            )

    def _choose(self, st, direction, distance, stop_along, leg_age):
        # Forecast both staying fast and downshifting. Allow for the still
        # unobserved part of the gait transition before committing.
        approach = max(0.0, aligned(direction, st.vx, st.vy)[0])
        facing = approach / max(1.0, st.speed)
        theta = atan2(direction[1], direction[0])
        direct = _axis(theta)
        gait_commands = [Drive(*direct, gait=g) for g in ("run", "walk")]
        speeds, _ = self.model.rollout(st, gait_commands, 0.25)
        self.inferences += 1
        run_ahead = max(0.0, aligned(direction, *speeds[0, :2])[0])
        walk_ahead = max(0.0, aligned(direction, *speeds[1, :2])[0])
        # Gate the transition on predicted travel rather than on the instant
        # speed threshold that also occurs at every start and sharp turn.
        threshold = max(215.0, stop_along + run_ahead + 65.0, walk_ahead + 195.0)
        if leg_age < 530 and not st.shift and st.gait == "run":
            # During the first stride, the normal braking animation may not
            # yet be active. Avoid switching before acceleration has settled.
            threshold = min(threshold, 215.0 + 0.08 * approach)
        if distance <= threshold and (st.speed < 80 or facing > 0.50 or distance < 205):
            self.slow = True
        if distance < max(575.0, stop_along + 2.0 * run_ahead + 180.0) or facing < 0.6 and st.speed > 175.0:
            self.sprint_done = True
        sprint = (
            self.allow_sprint
            and not self.slow
            and not self.sprint_done
            and (distance > 875.0 or st.shift)
            and direct[0] > 0.6
        )
        mode = "walk" if self.slow else "run"
        cmd = Drive(*direct, gait=mode, sprint=sprint)
        if st.speed < 55 or facing > 0.994 or sprint or (self.reroutes and leg_age < 130):
            return cmd, threshold
        # Candidate controls compensate for incoming lateral momentum. They
        # all have a component toward the new goal; no blind reversing pulses.
        side = aligned(direction, st.vx, st.vy)[1]
        sense = -1 if side > 0 else 1
        offsets = [0, 6, 12, 18] if 0.15 < facing < 0.9 else [0, 5, 10]
        commands = [Drive(*_axis(theta + radians(sense * a)), gait=mode) for a in offsets]
        y, spread = self.model.rollout(st, commands, 0.20)
        self.inferences += 1

        def cost(i):
            along, cross = aligned(direction, *y[i, :2])
            vf, vr = aligned(direction, *y[i, 2:])
            # Short-time cross track error competes with useful progress.
            return (
                abs(cross + 0.14 * vr)
                + 0.20 * abs(cross)
                - 0.46 * (along + 0.15 * vf)
                + 0.15 * offsets[i]
                + 0.65 * float(spread[i])
            )

        return commands[min(range(len(commands)), key=cost)], threshold

    def __call__(self, state, elapsed_ms):
        goal = self.goal
        if (
            state.get("quality") != "ready"
            or (state.get("control") or {}).get("can_move") is not True
            or (state.get("world") or {}).get("map_id") != "SP_OW_Main"
            or not (state.get("support") or {}).get("gait")
        ):
            raise TargetRuntimeError("steer_state_lost", "Expected controllable, calibrated ground movement.")
        st = self.history.observe(state)
        if st is None:
            raise TargetRuntimeError("steer_state_lost", "Expected controllable, calibrated ground movement.")
        p = state["pose"]["feet_xyz_cm"]
        dx, dy, dz = (a - b for a, b in zip(goal.feet_cm, p))
        d = hypot(dx, dy)
        if abs(dz) > goal.tolerance_z_cm:
            raise TargetRuntimeError("steer_height_mismatch", "Local target is on a different height.")
        if self.start is None:
            self.start = tuple(p)
            self.leg_ms = elapsed_ms
            self.plan_axis = unit(dx, dy)
            incoming = aligned(local(st.yaw, *self.plan_axis), st.vx, st.vy)[0]
            # Changing to a short leg while already walking should not cause
            # an immediate walk -> run -> walk toggle during a reversal.
            self.slow = d < 300.0 or (st.gait == "walk" and d <= 425.0)
            self.braking_sprint = (st.shift or st.gait == "sprint") and incoming < -0.35 * st.speed
            if self.braking_sprint:
                self.sprint_done = True
                # A full keyboard start can enter a long, variable stop
                # animation. Set the analog level from the first walk input.
                self.walk_scale = 0.85
        remaining, side = aligned(self.plan_axis, dx, dy)
        self.peak_past_goal = max(self.peak_past_goal, -remaining)
        self.peak_side = max(self.peak_side, abs(side))
        self.samples += 1
        self.last = dict(
            ms=round(elapsed_ms, 2),
            revision=goal.revision,
            distance_cm=round(d, 3),
            remaining_cm=round(remaining, 3),
            side_cm=round(side, 3),
        )
        if d <= goal.radius_cm and state["stationary"]:
            self.phase = "settled"
            return None
        if self.phase == "stride":
            self.phase = "coast"
            self.brake_ms = elapsed_ms
            self.release = dict(self.last)
            return self._command(state)
        if self.braking_sprint:
            # The cap can return to 'run' while still moving at sprint speed.
            # Release Shift and the old direction before requesting a walk.
            if st.shift or st.gait == "sprint" or st.speed > 275 or elapsed_ms - self.leg_ms < 220:
                return self._command(state)
            self.braking_sprint = False
            if self.slow and st.gait == "run":
                self.turn_gate = elapsed_ms
        if self.phase == "coast":
            if not state["stationary"] or elapsed_ms - self.brake_ms < 230:
                return self._command(state)
            # Short corrective taps can trigger an entire stride. Do not
            # oscillate back and forth across the point.
            if self.step is not None or d < 85 or self.corrections >= 1:
                self.phase = "outside"
                return None
            self.corrections += 1
            self.phase = "approach"
            self.slow = True
            self.sprint_done = True
            self.progress = None

        direction = local(st.yaw, *unit(dx, dy))
        if d <= 120 and state["stationary"] and not (st.forward or st.right):
            # Do not turn a few cm of error into a metre of travel. Wait for
            # the measured walking gait before sending a single fresh command.
            angle, self.step = _walking_step(st, direction, d, goal.radius_cm)
            if angle is None:
                self.phase = "stride_limited"
                return None
            if st.gait != "walk":
                return self._command(state, gait="walk")
            self.phase = "stride"
            return self._command(state, forward=0.95 * cos(angle), right=0.95 * sin(angle), gait="walk")
        t0 = perf_counter()
        brake_x, brake_y, sigma = self.model.stopping(st)
        self.inferences += 1
        along, lateral = aligned(direction, brake_x, brake_y)
        speed = aligned(direction, st.vx, st.vy)[0]
        # Reconsider on each new observation. Half a control cycle allows
        # for a remaining fractional step between decisions.
        lead = max(0.0, along) + max(0.0, speed) * 0.025
        self.last.update(
            stop_forward_cm=round(along, 3), stop_side_cm=round(lateral, 3), spread_cm=round(sigma, 3)
        )
        if d <= goal.radius_cm or (speed > 10 and d <= lead and abs(lateral) < max(65, d * 0.75)):
            self.phase = "coast"
            self.brake_ms = elapsed_ms
            self.release = dict(self.last)
            cmd = self._command(state)
        else:
            self._check_progress(st, elapsed_ms, d)
            choice, threshold = self._choose(st, direction, d, max(0.0, along), elapsed_ms - self.leg_ms)
            self.last["slow_at_cm"] = round(float(threshold), 3)
            # Start the gait change during the coasting frame. This short-leg
            # policy was calibrated with a separate reversal decision.
            if (
                self.turn_gate is None
                and self.slow
                and st.gait == "run"
                and st.speed > 275
                and speed < -0.75 * st.speed
                and (st.forward or st.right)
            ):
                self.turn_gate = elapsed_ms
            changing = (
                self.turn_gate is not None
                and elapsed_ms - self.turn_gate < 110
                and st.gait == "run"
                and speed < -35
            )
            # Start from rest in the selected gait before committing the
            # first stride. No forced pause on a reroute.
            if changing or (state["stationary"] and not (st.forward or st.right) and st.gait != choice.gait):
                cmd = self._command(state, gait=choice.gait)
            else:
                scale = self.walk_scale if choice.gait == st.gait == "walk" else 1.0
                cmd = self._command(
                    state,
                    forward=choice.forward * scale,
                    right=choice.right * scale,
                    gait=choice.gait,
                    sprint=choice.sprint,
                )
        self.inference_ms += (perf_counter() - t0) * 1000
        return cmd

    def report(self, pose, stationary):
        p = pose["feet_xyz_cm"]
        xy = dist(p[:2], self.goal.feet_cm[:2])
        z = abs(p[2] - self.goal.feet_cm[2])
        # Include the last direct read even if the input budget expired
        # before the coast finished. These metrics cover the newest leg.
        past, side = aligned(
            self.plan_axis or (1.0, 0.0), p[0] - self.goal.feet_cm[0], p[1] - self.goal.feet_cm[1]
        )
        peak = max(self.peak_past_goal, past)
        return dict(
            model=self.model.name,
            revision=self.goal.revision,
            phase=self.phase,
            position_ok=bool(stationary and xy <= self.goal.radius_cm and z <= self.goal.tolerance_z_cm),
            error_xy_cm=round(xy, 3),
            error_z_cm=round(z, 3),
            signed_final_cm=round(past, 3),
            peak_past_goal_cm=round(peak, 3),
            peak_overrun_cm=round(max(0.0, peak - self.goal.radius_cm), 3),
            peak_side_cm=round(max(self.peak_side, abs(side)), 3),
            last_release=self.release,
            walking_step=self.step,
            corrections=self.corrections,
            reroutes=self.reroutes,
            samples=self.samples,
            model_calls=self.inferences,
            decision_ms=round(self.inference_ms, 3),
        )
