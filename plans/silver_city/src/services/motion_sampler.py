"""On-demand live motion snapshots, paced streaming and bounded Aura collections."""
from __future__ import annotations

from collections import Counter, deque
from copy import deepcopy
from dataclasses import replace
from math import ceil
from threading import Lock
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from .motion_state import MotionEstimator
from .tab_hook_backend import BridgeUnavailable


def check_navigation_combat(state, phase):
    """Stop world navigation on a direct fight observation, even during a device handoff."""
    world = state.get("world") or {}
    if world.get("map_id") == "SP_OW_Main" and world.get("in_combat") is True:
        sample = state["sample"]
        raise TargetRuntimeError("navigation_combat", "World navigation interrupted by combat.",
                                 dict(phase=phase, feet_cm=(state.get("pose") or {}).get("feet_xyz_cm"),
                                      seq=sample.get("seq"), game_time_s=sample.get("game_time_s")))


def validate_sampling(hz, duration_ms):
    if type(hz) is not int or not 1 <= hz <= 60:
        raise TargetRuntimeError("motion_invalid", "Expected an integer sample rate of 1–60 Hz.")
    if duration_ms is not None and (type(duration_ms) is not int or not 100 <= duration_ms <= 60000):
        raise TargetRuntimeError("motion_invalid", "Expected a duration of 100–60000 ms.")


class MotionSampler:
    """One writer per stream. Consumers can read the last snapshot without waiting on I/O."""

    def __init__(self, reader, *, clock=monotonic, wait=sleep, source="live"):
        self.reader = reader
        self.clock = clock
        self.wait = wait
        self._origin = clock()
        self._estimate = MotionEstimator(source)
        self._lock = Lock()
        self._recent = deque(maxlen=256)
        self._resume = False
        self._input_epoch = None

    def _checkpoint(self, moving=False):
        scope = current_operation_scope()
        if scope is not None:
            control = scope.run_control
            if moving:
                # An input owner must unwind on pause and release immediately,
                # even while a passive observer is allowed to wait for resume.
                scope.checkpoint()
                if control is not None and (control.paused or control.epoch != scope.input_epoch):
                    raise TargetRuntimeError("movement_interrupted", "Movement sampling was interrupted.")
            else:
                scope.wait_if_paused()
            if control is not None:
                if self._input_epoch is not None and self._input_epoch != control.epoch:
                    self._resume = True
                self._input_epoch = control.epoch

    def _take(self, *, moving=False):
        self._checkpoint(moving)
        start = self.clock()
        error = None
        raw = {}
        pose = None
        try:
            self.reader.prepare()
            self._checkpoint(moving)
            start = self.clock()
            pose, raw = self.reader.read()
        except (TargetRuntimeError, BridgeUnavailable) as exc:
            error = exc.code
        end = self.clock()
        midpoint = (start + end) / 2
        self._checkpoint(moving)
        if self._resume:
            # Even a pause and immediate resume invalidates the pre-pause read.
            reset, pose = "resume", None
            self._resume = False
        else:
            reset = "read_failed" if error else None
        state = self._estimate.update(
            pose, (midpoint-self._origin)*1000, (end-start)*1000,
            generation=self.reader.generation, raw=raw, reset=reset, error=error)
        if getattr(self.reader, "interaction", False) is True:
            from .interaction_state import interaction_state
            state["interaction"] = interaction_state(state, raw.get("interaction"))
        self._recent.append((midpoint, state))
        return state, pose

    def sample(self):
        """Read immediately. A failure returns an invalid sample, never a cached position."""
        with self._lock:
            state, _ = self._take()
            return deepcopy(state)

    def now_ms(self):
        """Time relative to this stream, also used for input event timestamps."""
        return (self.clock() - self._origin) * 1000

    def control_sample(self, pid):
        """A single synchronized state. Never park a held input on scheduler pause."""
        if pid is None or pid != self.reader.pid or self._estimate.source != "live":
            raise TargetRuntimeError("motion_target_changed", "Expected a live sampler bound to this client.")
        with self._lock:
            state, _ = self._take(moving=True)
            return deepcopy(state)

    def movement_pose(self, pid):
        """Share the movement controller's pose read without a second polling loop."""
        if pid != self.reader.pid or pid is None:
            raise TargetRuntimeError("motion_target_changed", "Sampler is bound to another process.")
        with self._lock:
            state, pose = self._take(moving=True)
            lost_reference = state["sample"]["reset"] in (
                "map_changed", "clock_reset", "binding_changed", "position_jump", "clock_frozen")
            if state["quality"] == "invalid" or (state["control"] or {}).get("can_move") is False or lost_reference:
                raise TargetRuntimeError("movement_pose_unavailable", "Movement lost its sampling reference.",
                                         state["sample"])
            return pose

    def latest(self, max_age_ms=150):
        if type(max_age_ms) is not int or not 1 <= max_age_ms <= 5000:
            raise TargetRuntimeError("motion_invalid", "Invalid latest sample age limit.")
        if not self._recent:
            return None
        captured, state = self._recent[-1]
        age = round((self.clock() - captured)*1000, 3)
        if state["quality"] == "invalid" or state["sample"].get("duplicate") or age > max_age_ms:
            return None
        result = deepcopy(state)
        for field in ("support", "control", "world"):
            if result[field] is not None:
                result[field]["age_ms"] = max(result[field]["age_ms"], age)
        if age > 150:
            result["quality"] = "partial"
            if "interaction" in result:
                from .interaction_state import unavailable
                result["interaction"] = unavailable("stale")
        return result

    def recent(self):
        """Bounded history for diagnostics. History may contain invalid or old samples."""
        return [deepcopy(row) for _, row in self._recent.copy()]

    def inherit_stop(self, previous, pid, generation):
        """Seed derivatives only. The new drive must read its own first decision frame."""
        if (not isinstance(previous, MotionSampler) or previous is self or self._estimate.seq
                or self.reader.pid != pid or previous.reader.pid != pid
                or getattr(previous.reader, "target", None) is not getattr(self.reader, "target", None)
                or previous.clock is not self.clock or self._estimate.source != "live"):
            return None
        from .device_navigation import controlled

        with previous._lock:
            last = previous.latest(100)
            if (not last or not controlled(last) or last["sample"]["generation"] != generation
                    or last["support"]["gait"] not in ("walk", "run")):
                return None
            prior = previous._estimate
            # Keep the new recording's clock and sequence numbers independent.
            # Only the recent stationary window needs negative relative times.
            shift = previous._origin - self._origin
            self._estimate.history.extend(replace(s, time=s.time+shift)
                                          for s in prior.history if s.time+shift >= -.5)
            self._estimate.game_time = prior.game_time
            self._estimate.generation = generation
            self._estimate.level = prior.level
            self._estimate.epoch = prior.epoch
            self._input_epoch = previous._input_epoch
            return last

    def stream(self, *, hz=20, duration_ms=1000):
        """Yield immediately, skip missed slots and never queue overlapping queries."""
        validate_sampling(hz, duration_ms)
        period = 1 / hz
        first = self.clock()
        index, due = 0, first
        end = first + duration_ms / 1000 if duration_ms is not None else float("inf")
        while due < end:
            self._checkpoint()
            while self.clock() < due:
                self.wait(min(.025, max(0., due - self.clock())))
                self._checkpoint()
            if self.clock() >= end:
                break
            row = self.sample()
            yield row
            if row["sample"].get("error") in ("motion_access_denied", "motion_target_changed", "target_not_running",
                                               "window_target_lost", "motion_incompatible", "bridge_closed"):
                break
            index = max(index + 1, ceil((self.clock() - first) * hz - 1e-8))
            due = first + index * period

    def collect(self, *, hz=20, duration_ms=1000, include_samples=False):
        if type(include_samples) is not bool or duration_ms is None:
            raise TargetRuntimeError("motion_invalid", "A finite collection and boolean trace option are required.")
        counts = Counter()
        resets = Counter()
        start = self.clock()
        first_ms = last_ms = latest = None
        rows = []
        for state in self.stream(hz=hz, duration_ms=duration_ms):
            if include_samples:
                rows.append(state)
            latest = state
            sample = state["sample"]
            counts[state["quality"]] += 1
            if sample["reset"]:
                resets[sample["reset"]] += 1
            last_ms = sample["ms"]
            if first_ms is None:
                first_ms = last_ms
        total = sum(counts.values())
        span = last_ms - first_ms if total > 1 else 0
        result = {"ok": bool(latest and latest["quality"] != "invalid"), "target_pid": self.reader.pid,
                  "samples": total, "quality_counts": dict(counts), "resets": dict(resets),
                  "elapsed_ms": round((self.clock()-start)*1000, 2), "requested_hz": hz,
                  "observed_hz": round((total-1)*1000/span, 2) if span > 0 else None,
                  "latest": latest}
        if include_samples:
            result["states"] = rows
        return result
