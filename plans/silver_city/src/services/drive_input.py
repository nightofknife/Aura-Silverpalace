"""Renewable, game-window-only controls with an independent key release timer."""
from __future__ import annotations

from threading import Condition, Lock, Thread
import win32api
import win32con
import win32event

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_camera, movement_transport
from .forward_axis import ForwardAxis
from .walk_mode import request_gait


class WindowDrive:
    """Only the main thread holds the session and window mutexes."""

    def __init__(self, session, stop, *, hz=20, interaction=False, forward_axis=False):
        self.target = session.target
        self.hz = hz
        self.pid = background_camera._background(self.target)
        self.forward_axis = forward_axis
        self.stop = stop
        self.camera = session._camera_enabled
        self.keyboard = session._keys()
        self.scope = current_operation_scope()
        self.service = background_camera._status(self.pid)
        self.desktop_host = getattr(session, "_desktop_host", None)
        if self.desktop_host is not None:
            self.desktop_host.check(self.pid, self.service["generation"])
            self.service.update(control_transport="desktop_v1", desktop_pid=self.desktop_host.pid)
        self.axis = (ForwardAxis(self.pid, generation=self.service["generation"], check_binding=self.bound)
                     if forward_axis and self.desktop_host is None else None)
        self.sampler = session.motion_sampler(interaction=interaction)
        self.check()

    def _check_cancel(self):
        # A private desktop worker has a cancel signal but no RunControl.
        # Check it even between motion samples, e.g. while choosing a route.
        if self.scope is not None and self.scope.cancelled:
            raise TargetRuntimeError("movement_interrupted", "Movement was cancelled.")
        control = self.scope.run_control if self.scope else None
        if control is not None and (control.stopped or control.paused or control.epoch != self.scope.input_epoch):
            raise TargetRuntimeError("movement_interrupted", "Control interrupted or paused.")
        if win32event.WaitForSingleObject(self.stop, 0) == win32event.WAIT_OBJECT_0:
            raise TargetRuntimeError("movement_interrupted", "Movement was stopped.")
        if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
            raise TargetRuntimeError("movement_interrupted", "Manual cancellation.")

    def check(self):
        self._check_cancel()
        if background_camera._background(self.target, check_cancel=self._check_cancel) != self.pid:
            raise TargetRuntimeError("motion_target_changed", "The game window changed.")

    def check_manual_keys(self):
        # check() already requires a verified non-game foreground window
        # and checks the stop signal and Esc. Do not poll other apps' typing.
        self.check()

    def bound(self):
        # Releasing our own keys remains legal after user takeover. Never rebind.
        self.target.ensure_alive()
        if self.target.binding.pid != self.pid:
            raise TargetRuntimeError("motion_target_changed", "Cannot release keys into a new process.")

    def send(self, operation, value):
        self.bound()
        if self.forward_axis:
            if operation == "move" and value[0] == 0:
                return self.axis.set(value[1])
            if operation != "look":
                raise TargetRuntimeError("drive_invalid", "Forward input only accepts a scalar and camera.")
        if operation == "down":
            self.keyboard.key_down(value)
        elif operation == "up":
            self.keyboard.key_up(value)
        elif operation == "move":
            movement_transport.move_axes(self.pid, *value)
        elif operation == "look":
            background_camera._drive_look(self.pid, *value, hz=self.hz)
        elif operation == "sprint_release":
            movement_transport.release_sprint(self.pid)
        elif operation == "set_gait":
            request_gait(self.pid, value)
        else:
            raise ValueError(operation)


class DriveInputs:
    """One owner, one deadline. Slow policy, sensor and bridge calls cannot pin WASD."""

    def __init__(self, io, log):
        self.io, self.log = io, log
        self.forward_axis = getattr(io, "forward_axis", False) is True
        self.now = log.now
        self._keys = Condition()
        self._pipe = Lock()
        self.held = {}
        self.taps = {}
        self.axes = self.look = (0., 0.)
        self.analog = self.shift_dirty = False
        self._until = self.end = None
        self.closed = False
        self._failure = None
        self._cleanup_errors = []
        self.decision = None
        self._worker = Thread(target=self._watch, name="SilverDriveRelease", daemon=False)

    def start(self, end_ms):
        self.end = end_ms
        self._until = end_ms
        self._worker.start()

    def _send(self, op, value):
        t = self.now()
        try:
            self.io.send(op, value)
        except BaseException:
            self.log.event(op, value, t, "unknown", decision=self.decision)
            raise
        result = "posted" if op in ("up", "down") else "acknowledged"
        self.log.event(op, value, t, result, decision=self.decision)
        return t

    def _release(self, key):
        self._send("up", key)
        self.held.pop(key)
        self.taps.pop(key, None)

    def _press(self, key, pulse=False):
        self._ensure()
        stamp = self._send("down", key)
        self.held[key] = round(stamp, 3)
        if pulse:
            self.taps[key] = stamp + 80
            self._keys.notify()

    def _cleanup(self, fn, *args):
        try:
            fn(*args)
        except Exception as exc:
            self._cleanup_errors.append(getattr(exc, "code", str(exc)))

    def _watch(self):
        try:
            with self._keys:
                while not self.closed:
                    self.io.check()
                    now = self.now()
                    if now >= self._until:
                        if self._until < self.end:
                            self._failure = TargetRuntimeError("drive_expired", "No fresh control before expiry.")
                        break
                    for key, due in list(self.taps.items()):
                        if now >= due:
                            self._release(key)
                    next_due = min([self._until, *self.taps.values()])
                    self._keys.wait(min(.02, max(0., (next_due-self.now())/1000)))
        except Exception as exc:
            self._failure = exc
        finally:
            # Do not hold the keyboard lock across pipe traffic.
            with self._keys:
                self.closed = True
                for key in reversed(list(self.held)):
                    self._cleanup(self._release, key)
            with self._pipe:
                if self.analog:
                    self._cleanup(self._send, "move", (0., 0.))
                if any(self.look):
                    self._cleanup(self._send, "look", (0., 0.))
                if self.shift_dirty:
                    self._cleanup(self._send, "sprint_release", "left_shift")

    def check(self):
        if self._cleanup_errors:
            raise TargetRuntimeError("movement_stop_unknown", "Input release was not confirmed.",
                                     {"failures": list(self._cleanup_errors)})
        if self._failure:
            raise self._failure

    def _ensure(self):
        self.check()
        if self.closed or self.now() >= self._until:
            raise TargetRuntimeError("drive_expired", "Control expired before input could be sent.")
        self.io.check()
        if self.now() >= self._until:
            raise TargetRuntimeError("drive_expired", "Control expired while checking the game window.")

    def stop(self):
        with self._keys:
            self.closed = True
            self._keys.notify()
        self._worker.join()
        self.check()

    @property
    def released(self):
        return self.closed and not self._worker.is_alive() and not self.held and not self._cleanup_errors

    def snapshot(self):
        with self._keys:
            return dict(keys_since_ms=dict(self.held), right=self.axes[0], forward=self.axes[1],
                        analog=self.analog, look_pitch=self.look[0], look_yaw=self.look[1],
                        decision=self.decision)

    def apply(self, command, *, decision, until_ms, sprint=False, set_gait=None, jump=False):
        """Refresh held controls. Gait requests and jumps are single decisions."""
        right, forward = command.axes
        if self.forward_axis and (right or forward < 0 or sprint or set_gait is not None or jump):
            raise TargetRuntimeError("drive_invalid", "Unexpected non-axis input in forward mode.")
        directions = () if self.forward_axis else movement_transport.direction_keys(right, forward)
        analog = not directions and bool(right or forward)
        changed = self.axes != (right, forward)
        wanted = directions + (("left_shift",) if sprint else ())
        look = (command.look_pitch, command.look_yaw)
        if any(look) and not self.io.camera:
            raise TargetRuntimeError("input_capability_unsupported", "Camera disabled.")
        with self._keys:
            self._ensure()
            self.decision = decision
            self._until = min(until_ms, self.end)
            self._ensure()
            self._keys.notify()
            for key in reversed(list(self.held)):
                if key not in wanted and key not in self.taps:
                    self._release(key)

        # Neutralize the old layer before changing input sources. The guard
        # can release the keyboard independently if a pipe request stalls.
        with self._pipe:
            if self.analog and not analog:
                self._ensure()
                self._send("move", (0., 0.))
                self.analog = False
            if self.shift_dirty and not sprint:
                self._ensure()
                self._send("sprint_release", "left_shift")
                self.shift_dirty = False
        with self._keys:
            self._ensure()
            for key in wanted:
                if key not in self.held:
                    self._press(key)
                    if key == "left_shift":
                        self.shift_dirty = True
            if jump:
                self._press("space", pulse=True)
            self.axes = (right, forward)
        with self._pipe:
            if set_gait is not None:
                self._ensure()
                self._send("set_gait", set_gait)
            if analog and (not self.forward_axis or changed):
                self._ensure()
                self.analog = True
                self._send("move", self.axes)
            if any(look) or any(self.look):
                self._ensure()
                # A lost positive acknowledgement still needs neutralization.
                if any(look):
                    self.look = look
                self._send("look", look)
                self.look = look
