"""Bounded movement on the existing local Silver City input channel."""
from math import isfinite
from threading import Event, Lock, Thread
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io
from .drive_command import direction_keys


def move_axes(pid, right, forward):
    if not all(type(v) in (float, int) and -1 <= v <= 1 and isfinite(v) for v in (right, forward)):
        raise TargetRuntimeError("movement_invalid", "Invalid movement axes.")
    # The request timeout is not a hold duration. Clear only the MOVE
    # layer we own, never an independent LOOK.
    data = f"MOVE {right:.8f} {forward:.8f} 1 500\n".encode("ascii")
    reply = bridge_io.exchange(pid, data, operation="move", kind="movement", timeout_ms=750, mutating=True)
    applied = reply.get("applied")
    if (reply.get("ok") is not True or reply.get("command") != "move" or not isinstance(applied, dict)
            or applied.get("override") is not True or any(
                type(applied.get(k)) not in (int, float) or not abs(applied[k] - v) < 1.e-5
                for k, v in (("right", right), ("forward", forward)))):
        raise TargetRuntimeError("input_result_unknown", "Movement was not acknowledged.",
                                 {"reason": reply.get("reason", "invalid_reply")})


def release_sprint(pid):
    """Release only our logical left Shift after settling, without another press."""
    reply = bridge_io.exchange(pid, b"KEY_RELEASE LK_Key_LeftShift 600\n", operation="sprint_release",
                               kind="movement", timeout_ms=900, mutating=True)
    if (reply.get("ok") is not True or reply.get("command") != "key_release"
            or reply.get("released") is not True or reply.get("key") != "LK_Key_LeftShift"):
        raise TargetRuntimeError("movement_stop_unknown", "Logical sprint release not acknowledged.")


class TimedMovement:
    """One bounded input. A slow pose read cannot postpone the scheduled release."""

    MAX_GAP = .40

    def __init__(self, target, pid, keyboard):
        self.target = target
        self.pid = pid
        self.keyboard = keyboard
        self._lock = Lock()
        self._done = Event()
        self._expired = False
        self._error = None
        self._analog = None
        self._pressed = []
        self._closed = False
        self.keys = ()
        self.messages = 0
        self.started_at = self.stopped_at = None

    def _bound(self):
        self.target.ensure_alive()
        if self.target.binding.pid != self.pid:
            raise TargetRuntimeError("movement_target_changed", "Movement must stay on the original process.")

    def start(self, right, forward, duration_ms, *, sprint=False):
        if (type(duration_ms) is not int or not 50 <= duration_ms <= 5000 or type(sprint) is not bool
                or not all(type(v) in (int, float) and -1 <= v <= 1 for v in (right, forward))
                or not (right or forward)):
            raise TargetRuntimeError("movement_invalid", "Invalid movement axes, duration or sprint flag.")
        with self._lock:
            if self._closed or self.started_at is not None:
                raise TargetRuntimeError("movement_invalid", "A movement cannot be replayed.")
            self._bound()
            directions = direction_keys(right, forward)
            self.keys = directions + (("left_shift",) if sprint else ())
            self.started_at = self._last_check = monotonic()
            self._hold = duration_ms / 1000
            self._until = self.started_at + self._hold
            try:
                Thread(target=self._watch, name="SilverCityMovementStop", daemon=False).start()
                for key in self.keys:
                    self.keyboard.key_down(key)
                    self._pressed.append(key)
                if not directions:
                    self._analog = (right, forward)
                    self._send_axes()
            except BaseException:
                self._release_locked()
                self.check()
                raise

    def _send_axes(self):
        self._next = monotonic() + .016
        move_axes(self.pid, *self._analog)
        self.messages += 1

    def renew_direction(self, right, forward):
        """Extend a live keyboard hold by its original duration. Keep shared keys down.

        Only a fresh steering decision extends the deadline. The release thread
        still owns the old deadline if control stalls or the caller stops polling.
        Fixed movement scripts continue to use refresh() without extending it.
        """
        if not all(type(v) in (int, float) and -1 <= v <= 1 for v in (right, forward)):
            raise TargetRuntimeError("movement_invalid", "Invalid movement axes.")
        desired = direction_keys(right, forward)
        if not desired:
            raise TargetRuntimeError("movement_invalid", "Expected one of eight keyboard directions.")
        with self._lock:
            self.check()
            if self.started_at is None or self._closed:
                return False
            if self._analog is not None or "left_shift" in self.keys:
                raise TargetRuntimeError("movement_invalid", "Only a directional keyboard hold can be renewed.")
            now = monotonic()
            if now >= self._until or now - self._last_check >= self.MAX_GAP:
                self._release_locked()
                self.check()
                return False
            try:
                self._bound()
                for key in self.keys:
                    if key not in desired:
                        self.keyboard.key_up(key)
                        self._pressed.remove(key)
                for key in desired:
                    if key not in self.keys:
                        self.keyboard.key_down(key)
                        self._pressed.append(key)
                self.keys = desired
                self._last_check = now
                self._until = now + self._hold
                return True
            except BaseException:
                self._release_locked()
                self.check()
                raise

    def _watch(self):
        while True:
            with self._lock:
                if self._closed:
                    return
                now = monotonic()
                remaining = min(self._until, self._last_check + self.MAX_GAP) - now
                if remaining <= 0:
                    self._expired = now < self._until
                    self._release_locked()
                    return
            if self._done.wait(remaining):
                return

    def refresh(self):
        # One MOVE can play only the initial stride. Feed new samples during
        # the hold, without catching up delayed ticks or replaying failures.
        with self._lock:
            self.check()
            if self.started_at is None or self._closed:
                return
            now = monotonic()
            if now >= self._until or now - self._last_check >= self.MAX_GAP:
                self._expired = now < self._until
                self._release_locked()
                self.check()
                return
            self._last_check = now
            if self._analog is not None and now >= self._next:
                self._bound()
                self._send_axes()

    def _release_locked(self):
        if self._closed:
            return
        self._closed = True
        self._done.set()
        # Do not acquire the session mutex here. The controller can be
        # blocked in a pose call on another thread when the timer fires.
        for key in reversed(self._pressed):
            try:
                self._bound()
                self.keyboard.key_up(key)
            except Exception as exc:
                self._error = exc
        if self._analog is not None:
            try:
                self._bound()
                move_axes(self.pid, 0, 0)
            except Exception as exc:
                self._error = exc
        if self.started_at is not None and self._error is None:
            self.stopped_at = monotonic()

    def _release(self):
        with self._lock:
            self._release_locked()

    def check(self):
        if self._error is not None:
            raise TargetRuntimeError("movement_stop_unknown", "Could not confirm zero movement input.",
                                     {"cause": getattr(self._error, "code", str(self._error))}) from self._error
        if self._expired:
            raise TargetRuntimeError("movement_watchdog", "Movement stopped after missing input checks.")

    def stop(self):
        self._release()
        if self._error is not None:
            self.check()
