"""Feedback-driven continuous ground movement. One live state per decision."""
from __future__ import annotations

from copy import deepcopy
from math import ceil, dist
from time import sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_command import HANDOFF, Drive, invalid, validate_run
from .drive_input import DriveInputs
from .drive_recording import DriveLog
from .drive_schedule import ObservationSlots, next_forward_read
from .forward_axis import SPRINT, ForwardResponse
from .motion_sampler import check_navigation_combat


class _SpecialHandoff(Exception):
    """Unwind through input cleanup on automatic takeover or a selected prompt."""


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

    def __init__(self, io, *, directory=None, wait=sleep, observation_slots: ObservationSlots | None = None):
        self.observation_slots = observation_slots
        self.io = io
        self.now = io.sampler.now_ms
        self.directory, self.wait = directory, wait
        self.inputs = None
        self.initial = None
        self.gait = _Gait()
        self.forward_axis = getattr(io, "forward_axis", False) is True
        continuous = (getattr(io, "service", None) or {}).get("move_mode") == "continuous_forward"
        self.response = ForwardResponse(continuous=continuous) if self.forward_axis else None
        self.revision = self.last_jump = self.seq = -1
        self.progress = None
        self.last_clock = None
        self.started = self.ended = None
        self.capture_handoff = False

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
        releasing = self.forward_axis and self.response.braking and held is not None
        state["command"] = dict(forward=forward, right=right, direction_active=bool(forward or right) and not releasing,
                                sprint_requested=forward == SPRINT if self.forward_axis else "left_shift" in keys,
                                jump_requested="space" in keys,
                                gait_at_start=self.initial or "unknown")
        self.log.frame(phase, state, held, prior)
        self._check()
        if sample["generation"] == self.io.service["generation"]:
            check_navigation_combat(state, phase)
        control = state["control"] or {}
        t = sample.get("game_time_s")
        if (self.capture_handoff and phase in ("active", "coast") and state["quality"] == "ready"
                and not sample.get("duplicate") and not sample.get("reset") and t is not None
                and not sample.get("error") and sample["read_ms"] <= 150 and 0 <= self.now()-sample["ms"] < 150
                and sample["generation"] == self.io.service["generation"]
                and control.get("local_pawn") is True and sample.get("center_source") == "player"
                and (state.get("world") or {}).get("map_id") == "SP_OW_Main"
                and ((state.get("interaction") or {}).get("evidence") or {}).get("busy") is True):
            raise _SpecialHandoff(state)
        if (state["quality"] == "invalid" or sample["reset"] or sample["read_ms"] > 150
                or self.now() - sample["ms"] >= 150 or t is None
                or sample["generation"] != self.io.service["generation"]
                or control.get("can_move") is not True or control.get("local_pawn") is not True
                or (state["world"] or {}).get("map_id") != "SP_OW_Main"):
            detail = dict(sample)
            if (sample.get("generation") == self.io.service["generation"] and not sample.get("error")
                    and not sample.get("reset") and control.get("local_pawn") is True
                    and sample.get("center_source") == "player" and state.get("world")
                    and state["world"].get("map_id") == "SP_OW_Main"
                    and state["world"].get("in_combat") is False):
                if control.get("cursor_visible") is True:
                    detail["cursor_visible"] = True
                elif control.get("can_move") is True and sample["read_ms"] > 150:
                    detail["delayed_observation"] = True
            raise TargetRuntimeError("drive_state_lost", "Live motion or world control was lost.", detail)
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
        if self.forward_axis:
            cmd = self.response.apply(cmd, state["support"]["gait"], state["sample"]["ms"],
                                      held=state["command"]["forward"])
        if cmd.revision > self.revision:
            self.seq = -1
        self.revision = cmd.revision
        if cmd.seq is not None:
            self.seq = cmd.seq
        if (cmd.look_yaw or cmd.look_pitch) and state["control"]["can_look"] is not True:
            raise TargetRuntimeError("drive_look_blocked", "Camera input unavailable.")
        held = self.inputs.snapshot()["keys_since_ms"]
        sprint, set_gait = (False, None) if self.forward_axis else self.gait.choose(cmd, held, self.now())
        jump = cmd.jump_id is not None and cmd.jump_id > self.last_jump
        if jump:
            if ("space" in held or self.gait.pending or state["control"]["can_jump"] is not True
                    or state["support"]["grounded"] is not True):
                raise TargetRuntimeError("drive_jump_blocked", "Cannot submit a jump in this state.")
            self.last_jump = cmd.jump_id
        until = state["sample"]["ms"] + 150
        if cmd.expires_ms is not None:
            until = min(until, self.started+cmd.expires_ms)
        decision = self.log.decide(state, cmd, walk_release=self.forward_axis and self.response.braking,
                                   requested_forward=self.response.requested_forward if self.forward_axis else None)
        self.inputs.apply(cmd, decision=decision, until_ms=until, sprint=sprint, set_gait=set_gait, jump=jump)

    def _control(self, policy, duration_ms, phase="active", *, landing=None):
        # The first call can repeat the game clock from the preceding idle
        # read. Do not spend the first control's duration on a duplicate.
        while True:
            read_started = self.now()
            state = self._sample(phase)
            if state is not None:
                break
            self._until(self.now()+(10 if landing or self.forward_axis else self.period))
        if landing is not None:
            from .device_navigation import controlled, feet
            if (not controlled(state) or self.gait.stable != self.initial
                    or state["sample"]["epoch"] != landing["sample"]["epoch"]
                    or state["sample"]["game_time_s"] <= landing["sample"]["game_time_s"]
                    or dist(feet(state), feet(landing)) > 2):
                raise TargetRuntimeError("drive_state_lost", "Landing changed before the first new decision.",
                                         state["sample"])
            self.io.check_manual_keys()
        if getattr(self.io, "desktop_host", None) is not None:
            from .desktop_session import DesktopDriveInputs
            self.inputs = DesktopDriveInputs(self.io, self.log)
        else:
            self.inputs = DriveInputs(self.io, self.log)
        self.started = self.now()
        end = self.started + duration_ms
        self.inputs.start(end)
        index = 0
        finishing = False
        try:
            while self.now() < end:
                if state is not None:
                    self._progress(state)
                    cmd = None if finishing else policy(deepcopy(state), self.now()-self.started)
                    self._check()
                    if self.now() >= end:
                        break
                    if cmd is None:
                        # A normal policy completion may use the remaining
                        # lease to settle a walk. Never call the policy again.
                        if not self.forward_axis or not self.response.can_finish_walk(
                                state["support"]["gait"], state["command"]["forward"]):
                            break
                        finishing = True
                        cmd = Drive(revision=max(0, self.revision))
                    if cmd is HANDOFF:
                        item = state.get("interaction") or {}
                        if (not self.capture_handoff or item.get("selection") != "selected"
                                or item.get("usable") is not True or phase != "active"):
                            invalid("A prompt handoff requires an active drive and a usable selection.")
                        raise _SpecialHandoff(state)
                    if not isinstance(cmd, Drive):
                        invalid("A drive policy must return Drive or None.")
                    self._apply(state, cmd)
                    if finishing and not self.response.braking:
                        break
                if self.forward_axis:
                    # Count the read, policy and confirmed input in the same
                    # period. A late command leaves no artificial idle time.
                    due = min(end, next_forward_read(read_started, self.now(), self.period,
                                                     duplicate=state is None))
                    if self.observation_slots is not None and state is not None and due < end:
                        self.observation_slots.offer(due - self.now())
                else:
                    index = max(index+1, ceil((self.now()-self.started)/self.period))
                    due = min(end, self.started+index*self.period)
                self._until(due)
                read_started = self.now()
                if read_started >= end:
                    break
                state = self._sample(phase)
        finally:
            self.inputs.stop()
            self.ended = self.now()
            # Losing a receipt closes the wire but does not prove release.
            # Keep the owner's unresolved state for the failure record.
            if self.inputs.released:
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

    def run(self, policy, *, duration_ms, hz=20, restore_gait=True, record=True, capture_handoff=False,
            resume_sampler=None):
        validate_run(duration_ms, hz, restore_gait, record)
        if not callable(policy) or hasattr(self, "log") or type(capture_handoff) is not bool:
            invalid("Expected a new controller and callable feedback policy.")
        self.capture_handoff = capture_handoff
        self.period = 1000 / hz
        self.log = DriveLog(self.now, hz=hz, duration_ms=duration_ms, service=self.io.service,
                            record=record, directory=self.directory, forward_axis=self.forward_axis)
        try:
            landing = (self.io.sampler.inherit_stop(resume_sampler, self.io.pid, self.io.service["generation"])
                       if resume_sampler is not None else None)
            if landing is None:
                initial = self._stationary("warmup", 1600)
                self.initial = initial["support"]["gait"]
            else:
                self.initial = landing["support"]["gait"]
                self.gait.observe(self.initial, self.now())
            self._control(policy, duration_ms, landing=landing)
            elapsed_ms = self.ended - self.started
            stopped = self._stationary("coast", 4000)
            # An axis has no persistent walk selection to toggle after release.
            final = self._restore(stopped) if restore_gait and not self.forward_axis else stopped
            self._check()
        except _SpecialHandoff as signal:
            # _control has synchronously released all owned keys and camera axes.
            # The owner will confirm a fresh selection or observe an automatic
            # takeover. Never restore gait or send another command here.
            self._check()
            return self.log.finish(None, released=True, stationary=False, background=True, system_input=False,
                                   **self._axis_report(),
                                   initial_gait=self.initial, handoff=signal.args[0], resumed=landing is not None,
                                   active_ms=round(self.ended-self.started, 3) if self.ended is not None else 0.)
        except BaseException as exc:
            released = self.inputs is None or self.inputs.released
            if isinstance(exc, TargetRuntimeError) and exc.code in (
                    "drive_expired", "drive_state_lost", "input_result_unknown", "navigation_combat",
                    "navigation_traffic_unavailable", "navigation_traffic_blocked", "navigation_traffic_displaced",
                    "movement_stalled", "navigation_no_stride", "navigation_handoff_blocked", "public_host_rejected"):
                exc.detail = {**(exc.detail or {}), "input_released": released}
            self.log.finish(exc, released=released, initial_gait=self.initial, **self._axis_report())
            raise
        return self.log.finish(None, released=True, stationary=True, background=True, system_input=False,
                               **self._axis_report(),
                               resumed=landing is not None,
                               initial_gait=self.initial, gait_after_motion=stopped["support"]["gait"],
                               final_gait=final["support"]["gait"], switches=self.gait.switches,
                               active_ms=round(elapsed_ms, 3), revision=self.revision)

    def _axis_report(self):
        if self.response is None:
            return {}
        return dict(forward_stop_retries=getattr(getattr(self.io, "axis", None), "stop_retries", 0),
                    run_latched_frames=self.response.run_latched_frames,
                    sprint_neutralizations=self.response.releases, sprint_wait_frames=self.response.frames,
                    walk_releases=self.response.walk_releases)
