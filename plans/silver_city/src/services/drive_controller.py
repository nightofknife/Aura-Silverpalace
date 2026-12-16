"""Feedback-driven continuous ground movement. One live state per decision."""
from __future__ import annotations

from copy import deepcopy
from math import ceil, dist
from time import sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_command import Drive, invalid, validate_run
from .drive_input import DriveInputs
from .drive_recording import DriveLog


class _Gait:
    def __init__(self):
        self.observed = self.stable = self.pending = None
        self.since = None
        self.switches = 0
        self.shift_released = False
        self.run_requested_ms = None

    def observe(self, gait, ms):
        self.stable = gait if gait == self.observed else None
        self.observed = gait
        if self.pending:
            if self.stable == self.pending:
                self.pending = None
            elif ms - self.since > 1300:
                raise TargetRuntimeError("drive_gait_unconfirmed", "The requested gait was not confirmed.",
                                         {"requested": self.pending, "observed": gait})

    def choose(self, command, held, ms):
        running = bool(command.forward > 0 and command.gait == "run" and not command.sprint)
        if not running:
            self.run_requested_ms = None
        elif self.run_requested_ms is None:
            self.run_requested_ms = ms
        if self.pending:
            return False, None
        if "left_shift" in held:
            self.shift_released = not command.sprint
            return command.sprint, None
        # A short Shift press may finish while the cap still reads run. Its
        # sprint transition can arrive several frames later while W stays down.
        if self.stable == "walk" or not held:
            self.shift_released = False
        # A long sprint can continue while W is held, even after both Shift
        # releases were acknowledged. Use the explicit walk selector when
        # requested, never treat a lingering sprint cap as ordinary running.
        lingering = self.shift_released and self.stable == "sprint"
        # Run is already selected during a latched sprint, so another run
        # selection alone does nothing. If an explicit run request persisted,
        # cancel sprint via walk once, wait for confirmation, then select run.
        # A transient delay after Shift up must not immediately force a walk.
        release_to_run = lingering and running and ms - self.run_requested_ms >= 235
        release_to_walk = lingering and command.gait == "walk" and not command.sprint
        if self.stable not in ("walk", "run") and not (release_to_run or release_to_walk):
            return False, None
        # Shift exits walk mode in the client. Read back the resulting base
        # gait on release, without racing Shift with a separate run request.
        if command.sprint:
            self.shift_released = False
            return True, None
        want = "walk" if release_to_run else command.gait
        if want == "keep" or self.stable == want:
            return False, None
        self.shift_released = False
        self.pending, self.since = want, ms
        self.switches += 1
        return False, want


class DriveController:
    """The policy runs on the caller, not the independent release thread."""

    def __init__(self, io, *, directory=None, wait=sleep):
        self.io = io
        self.now = io.sampler.now_ms
        self.directory, self.wait = directory, wait
        self.inputs = None
        self.initial = None
        self.gait = _Gait()
        self.revision = self.last_jump = self.seq = -1
        self.progress = None
        self.last_clock = None
        self.started = self.ended = None

    def _check(self):
        if self.inputs:
            self.inputs.check()
        self.io.check()

    def _until(self, due):
        while True:
            self._check()
            remaining = due-self.now()
            if remaining <= 0:
                return
            self.wait(min(remaining, 20)/1000)

    def _sample(self, phase):
        self._check()
        prior = self.log.event_count
        held = self.inputs.snapshot() if self.inputs else None
        state = self.io.sampler.control_sample(self.io.pid)
        sample = state["sample"]
        keys = held["keys_since_ms"] if held else {}
        right, forward = (held["right"], held["forward"]) if held else (0., 0.)
        state["command"] = dict(forward=forward, right=right, direction_active=bool(forward or right),
                                sprint_requested="left_shift" in keys, jump_requested="space" in keys,
                                gait_at_start=self.initial or "unknown")
        self.log.frame(phase, state, held, prior)
        self._check()
        control = state["control"] or {}
        t = sample.get("game_time_s")
        if (state["quality"] == "invalid" or sample["reset"] or sample["read_ms"] > 150
                or self.now() - sample["ms"] >= 150 or t is None
                or sample["generation"] != self.io.service["generation"]
                or control.get("can_move") is not True or control.get("local_pawn") is not True
                or (state["world"] or {}).get("map_id") != "SP_OW_Main"):
            raise TargetRuntimeError("drive_state_lost", "Live motion or world control was lost.", sample)
        if sample.get("duplicate") or t == self.last_clock:
            return None
        self.last_clock = t
        if ((state["velocity"] or {}).get("source") != "game" or not state["support"]
                or state["support"]["grounded"] is None or sample.get("center_source") != "player"
                or phase != "warmup" and state["quality"] != "ready"):
            raise TargetRuntimeError("drive_state_lost", "Incomplete direct motion data.", sample)
        self.gait.observe(state["support"]["gait"], sample["ms"])
        return state

    def _stationary(self, phase, budget_ms):
        start = self.now()
        while self.now() < start + budget_ms:
            now = self.now()
            state = self._sample(phase)
            if (state and state["sample"]["ms"] - start >= 200 and state["quality"] == "ready"
                    and state["stationary"] and state["support"]["grounded"] is True
                    and self.gait.stable in ("run", "walk") and self.gait.pending is None):
                return state
            self._until(now + self.period)
        if self.gait.stable is None:
            raise TargetRuntimeError("movement_gait_unknown", "No confirmed walk/run limits.")
        raise TargetRuntimeError("movement_not_settled", "Expected a stationary, grounded player.")

    def _progress(self, state):
        xyz, now = state["pose"]["feet_xyz_cm"], state["sample"]["ms"]
        if not (state["command"]["direction_active"] and state["support"]["grounded"]):
            self.progress = None
        elif self.progress is None or dist(self.progress[0][:2], xyz[:2]) >= 2:
            self.progress = xyz, now
        elif now-self.progress[1] >= 850:
            raise TargetRuntimeError("movement_stalled", "No ground progress under continuous input.")

    def _apply(self, state, cmd):
        elapsed = self.now()-self.started
        if cmd.revision < self.revision:
            self.log.decide(state, cmd, "stale_revision")
            return
        if cmd.revision == self.revision and cmd.seq is not None and cmd.seq <= self.seq:
            self.log.decide(state, cmd, "stale_sequence")
            return
        if cmd.expires_ms is not None and elapsed >= cmd.expires_ms:
            self.log.decide(state, cmd, "expired")
            return
        if cmd.revision > self.revision:
            self.seq = -1
        self.revision = cmd.revision
        if cmd.seq is not None:
            self.seq = cmd.seq
        if (cmd.look_yaw or cmd.look_pitch) and state["control"]["can_look"] is not True:
            raise TargetRuntimeError("drive_look_blocked", "Camera input unavailable.")
        held = self.inputs.snapshot()["keys_since_ms"]
        sprint, set_gait = self.gait.choose(cmd, held, self.now())
        jump = cmd.jump_id is not None and cmd.jump_id > self.last_jump
        if jump:
            if ("space" in held or self.gait.pending or state["control"]["can_jump"] is not True
                    or state["support"]["grounded"] is not True):
                raise TargetRuntimeError("drive_jump_blocked", "Cannot submit a jump in this state.")
            self.last_jump = cmd.jump_id
        until = state["sample"]["ms"] + 150
        if cmd.expires_ms is not None:
            until = min(until, self.started+cmd.expires_ms)
        decision = self.log.decide(state, cmd)
        self.inputs.apply(cmd, decision=decision, until_ms=until, sprint=sprint, set_gait=set_gait, jump=jump)

    def _control(self, policy, duration_ms, phase="active"):
        # The first call can repeat the game clock from the preceding idle
        # read. Do not spend the first control's duration on a duplicate.
        while True:
            state = self._sample(phase)
            if state is not None:
                break
            self._until(self.now()+self.period)
        self.inputs = DriveInputs(self.io, self.log)
        self.started = self.now()
        end = self.started + duration_ms
        self.inputs.start(end)
        index = 0
        try:
            while self.now() < end:
                if state is not None:
                    self._progress(state)
                    cmd = policy(deepcopy(state), self.now()-self.started)
                    self._check()
                    if cmd is None or self.now() >= end:
                        break
                    if not isinstance(cmd, Drive):
                        invalid("A drive policy must return Drive or None.")
                    self._apply(state, cmd)
                index = max(index+1, ceil((self.now()-self.started)/self.period))
                self._until(min(end, self.started+index*self.period))
                if self.now() >= end:
                    break
                state = self._sample(phase)
        finally:
            self.inputs.stop()
            self.ended = self.now()
            self.inputs = None

    def _restore(self, state):
        if state["support"]["gait"] == self.initial:
            return state
        self.progress = None
        def restore(state, elapsed):
            if self.gait.stable == self.initial and not self.gait.pending:
                return None
            return Drive(gait=self.initial, revision=max(0, self.revision))
        self._control(restore, 1600, "restore")
        result = self._stationary("restored", 1300)
        if result["support"]["gait"] != self.initial:
            raise TargetRuntimeError("drive_gait_unconfirmed", "Could not restore the starting gait.")
        return result

    def run(self, policy, *, duration_ms, hz=20, restore_gait=True, record=True):
        validate_run(duration_ms, hz, restore_gait, record)
        if not callable(policy) or hasattr(self, "log"):
            invalid("Expected a new controller and callable feedback policy.")
        self.period = 1000 / hz
        self.log = DriveLog(self.now, hz=hz, duration_ms=duration_ms, service=self.io.service,
                            record=record, directory=self.directory)
        try:
            initial = self._stationary("warmup", 1600)
            self.initial = initial["support"]["gait"]
            self._control(policy, duration_ms)
            elapsed_ms = self.ended - self.started
            stopped = self._stationary("coast", 4000)
            final = self._restore(stopped) if restore_gait else stopped
            self._check()
        except BaseException as exc:
            self.log.finish(exc, released=self.inputs is None or self.inputs.released, initial_gait=self.initial)
            raise
        return self.log.finish(None, released=True, stationary=True, background=True, system_input=False,
                               initial_gait=self.initial, gait_after_motion=stopped["support"]["gait"],
                               final_gait=final["support"]["gait"], switches=self.gait.switches,
                               active_ms=round(elapsed_ms, 3), revision=self.revision)
