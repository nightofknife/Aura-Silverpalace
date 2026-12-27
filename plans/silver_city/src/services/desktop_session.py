"""One verified desktop host per gameplay session. No automatic legacy write fallback."""
from __future__ import annotations

from contextlib import contextmanager
from math import floor
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .desktop_control import DesktopControl
from .drive_command import direction_keys
from .forward_axis import SPRINT
from .read_service import mutable


class DesktopHost:
    """A reader plus short-lived exclusive action ownership, never a second input owner."""
    def __init__(self, reader):
        self.reader = reader
        self.identity = reader.identity
        self.pid = reader.source.desktop_pid
        if not self.pid:
            raise ValueError("Select the read/write desktop host explicitly.")

    def check(self, pid, generation):
        if (self.reader.closed or self.reader.identity != self.identity or
                self.identity.pid != pid or self.identity.generation != generation):
            raise TargetRuntimeError("desktop_session_changed", "Desktop session changed.")

    def writer(self, pid, generation):
        self.check(pid, generation)
        return DesktopControl(self.pid, pid, generation)

    def verify(self):
        from .read_transport import RegisteredReads
        self.check(self.identity.pid, self.identity.generation)
        probe = RegisteredReads(self.identity, desktop_pid=self.pid)
        try:
            status = probe.desktop_status()
        finally:
            probe.close()
        self.check(self.identity.pid, self.identity.generation)
        if (status.get("ready") is not True or status.get("connected") is not True
                or type(status.get("control_protocol")) is not int or status["control_protocol"] != 1
                or status.get("control_owned") is not False or status.get("control_faulted") is not False
                or status.get("input_capable") is not True or status.get("control_ready") is not True):
            raise TargetRuntimeError("desktop_input_unavailable", "Current desktop host has no ready input channel.")
        return status

    def _once(self, pid, generation, name, timeout_ms):
        self.check(pid, generation)
        frame = self.reader.read_once(name, timeout_ms=timeout_ms, require_complete=False)
        self.check(pid, generation)
        if frame is None or frame.identity != self.identity:
            raise TargetRuntimeError("desktop_sample_missing", "No fresh desktop observation.", {"topic": name})
        return frame

    def _reply(self, pid, generation, name, timeout_ms):
        frame = self._once(pid, generation, name, timeout_ms)
        text = frame.value.wire
        # Motion and combat must still run their own estimator / policy,
        # including duplicate-clock and explicit stop-reason handling.
        if not isinstance(text, str) or not text:
            raise TargetRuntimeError("desktop_invalid_sample", "Unavailable desktop observation.",
                                     {"topic": name, "reason": frame.value.reason})
        return dict(ok=True, pid=pid, generation=generation, result=text)

    def motion_reply(self, pid, generation, *, interaction, timeout_ms):
        return self._reply(pid, generation, "interaction" if interaction else "player", timeout_ms)

    def combat_reply(self, pid, generation):
        return self._reply(pid, generation, "combat", 450)

    def environment(self):
        try:
            frame = self._once(self.identity.pid, self.identity.generation, "environment", 350)
        except TargetRuntimeError as exc:
            if exc.code != "desktop_sample_missing":
                raise
            # A write fence can supersede an observation in flight. Preserve
            # the planner's normal expiration logic, never fabricate free space.
            from .environment_reader import EnvironmentReader
            return EnvironmentReader._unusable("delayed_sample")
        if frame.data is None:
            raise TargetRuntimeError("navigation_traffic_unavailable", "No current environment.",
                                     {"reason": frame.value.reason})
        scene = mutable(frame.data)
        scene["sample"]["age_ms"] = frame.age_ms
        return scene

    @contextmanager
    def exclusive(self, target):
        with target.operation():
            target.ensure_alive()
            with self.writer(target.binding.pid, self.identity.generation) as client:
                yield client


class DesktopDriveInputs:
    """Convert exactly one existing drive decision into one combined control frame."""
    def __init__(self, io, log):
        self.io, self.log = io, log
        self.writer = io.desktop_host.writer(io.pid, io.service["generation"])
        self.held = {}
        self.axes = self.look = (0., 0.)
        self.decision = None
        self.end = self._until = None
        self.closed = False
        self._released = False
        self._lost = False

    @property
    def released(self):
        return self._released

    def start(self, end_ms):
        self.end = self._until = end_ms
        self.io.check_manual_keys()
        self.writer.open()

    def check(self):
        if self._lost:
            raise TargetRuntimeError("input_result_unknown", "Previous action was not confirmed.")
        if self.closed or (self._until < self.end and self.log.now() >= self._until):
            raise TargetRuntimeError("drive_expired", "Desktop drive lease expired.")

    def snapshot(self):
        return dict(keys_since_ms=dict(self.held), right=self.axes[0], forward=self.axes[1],
                    analog=any(self.axes), look_pitch=self.look[0], look_yaw=self.look[1], decision=self.decision)

    def _submit(self, name, value, send):
        self.io.check_manual_keys()
        self.check()
        at = self.log.now()
        remaining = min(150, floor(self._until - at))
        if remaining <= 0:
            raise TargetRuntimeError("drive_expired", "No lease remaining for this decision.")
        try:
            receipt = send(remaining)
        except TargetRuntimeError as exc:
            self._lost = exc.code == "input_result_unknown"
            self.log.event(name, value, at, "unknown" if self._lost else "rejected", decision=self.decision)
            raise
        self.log.event(name, dict(value=value, host_seq=receipt["seq"]), at, "acknowledged",
                       decision=self.decision)

    def apply(self, command, *, decision, until_ms, sprint=False, set_gait=None, jump=False):
        self.check()
        if not self.io.camera and (command.look_pitch or command.look_yaw):
            raise TargetRuntimeError("input_capability_unsupported", "Camera disabled.")
        self.decision = decision
        self._until = min(until_ms, self.end)
        right, forward = command.axes
        pitch, yaw = command.look_pitch, command.look_yaw
        if self.io.forward_axis:
            if right or forward < 0 or sprint or set_gait is not None or jump:
                raise TargetRuntimeError("drive_invalid", "Unexpected non-axis input in forward mode.")
            sprint = forward == SPRINT
        # The policy has already checked whether these edges are necessary.
        # Never lengthen a sensor's deadline to fit a tap or resubmit it.
        if set_gait is not None:
            self._submit("set_gait", set_gait, lambda ttl: self.writer.tap("gait", ttl_ms=ttl))
        if jump:
            self._submit("jump", command.jump_id, lambda ttl: self.writer.tap("jump", ttl_ms=ttl))
        self._submit("drive", (right, forward, pitch, yaw, sprint),
                     lambda ttl: self.writer.drive(right, forward, pitch, yaw, sprint=sprint, ttl_ms=ttl))
        self.axes = (right, forward)
        self.look = (pitch, yaw)
        keys = direction_keys(right, forward) if not self.io.forward_axis else ()
        keys += ("left_shift",) if sprint else ()
        now = self.log.now()
        self.held = {k: self.held.get(k, now) for k in keys}

    def stop(self):
        if self.closed:
            return
        self.closed = True
        at = self.log.now()
        try:
            result = self.writer.close()
        except TargetRuntimeError:
            self.log.event("desktop_release", None, at, "unknown", decision=self.decision)
            raise
        self._released = result is not None and not result.get("active", True)
        self.log.event("desktop_release", None, at, "acknowledged" if self.released else "unknown",
                       decision=self.decision)
        if not self._released and not self._lost:
            raise TargetRuntimeError("movement_stop_unknown", "Host did not confirm neutral controls.")
        self.held.clear()
        self.axes = self.look = (0., 0.)


class DesktopTimedAxes:
    """Retain a bounded Move's direction while its camera controller turns.

    Only checked movement ticks renew a hold. A late tick cannot restart the
    same movement. A finished movement never extends into a remaining turn.
    """
    def __init__(self, writer, *, clock=monotonic):
        self.writer, self.clock = writer, clock
        self.keys = ()
        self.messages = 0
        self.started_at = self.stopped_at = self._end = None
        self._right = self._forward = 0.
        self._sprint = self._dirty = self._lost = False
        self._next = self._lease = None

    def check(self):
        if self._lost:
            raise TargetRuntimeError("input_result_unknown", "Timed input lost its acknowledgement.")
        now = self.clock()
        if self._end is not None and self._lease is not None and self._lease < self._end and now >= self._lease:
            raise TargetRuntimeError("drive_expired", "Movement tick missed the host deadline.")

    def start(self, right, forward, duration_ms, *, sprint=False):
        if self.started_at is not None:
            raise TargetRuntimeError("movement_invalid", "Timed drive already started.")
        self.keys = direction_keys(right, forward) + (("left_shift",) if sprint else ())
        self.started_at = self.clock()
        self._end = self.started_at + duration_ms/1000.
        self._right, self._forward, self._sprint = right, forward, sprint
        self._drive()

    def refresh(self):
        if self._end is None:
            return
        self.check()
        now = self.clock()
        if now >= self._end:
            self.stop()
        elif self._next is not None and now >= self._next:
            self._drive()

    def _drive(self, pitch=0., yaw=0.):
        self.check()
        now = self.clock()
        if self._end is not None and self._end-now < .001:
            self.stop()
            if not (pitch or yaw):
                return
        ttl = 150 if self._end is None else min(150, max(1, floor((self._end-now)*1000)))
        self._dirty = True
        self._send(self.writer.drive, self._right, self._forward, pitch, yaw, sprint=self._sprint, ttl_ms=ttl)
        self.messages += 1
        if self._end is not None:
            self._next = now + .050
            self._lease = min(self._end, now + .150)

    def look(self, pitch, yaw):
        self._drive(pitch, yaw)

    def _send(self, send, *args, **kwargs):
        try:
            return send(*args, **kwargs)
        except TargetRuntimeError as exc:
            # A lost reply already detached the stream. Do not mask the
            # original error with a second command to a closed transport.
            if exc.code == "input_result_unknown":
                self._lost = True
                self._dirty = False
                self._end = None
            raise

    def pulse(self, action):
        # A paired tap clears any previous hold in the host.
        self.check()
        self._send(self.writer.tap, action)
        self._dirty = False
        if self._end is not None:
            self._next = self.clock()
            self.refresh()

    def stop(self):
        end, self._end = self._end, None
        self._right = self._forward = 0.
        self._sprint = False
        if self._dirty:
            self._dirty = False
            reply = self._send(self.writer.stop)
            if reply.get("active") is not False:
                raise TargetRuntimeError("movement_stop_unknown", "Timed movement release not confirmed.")
        if end is not None:
            self.stopped_at = self.clock()
