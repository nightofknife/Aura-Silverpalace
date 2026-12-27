"""Single-use, acknowledged controls for the local PC desktop host.

Only named actions and normalized axes have a wire representation. A lost
receipt ends the session. The host watchdog owns release on disconnection.
"""

from __future__ import annotations

import json
from math import hypot
from struct import Struct
from threading import Lock
from time import monotonic_ns

import pywintypes

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io

_PREFIX = r"\\.\pipe\AuraSilverControl_"
_REQUEST = Struct("<4sHHIIIIQQffffII")
_REPLY = Struct("<4sIIIII")
_XY = Struct("<ff")
_OPEN, _DRIVE, _TAP, _STOP, _CLOSE = range(1, 6)
_OPS = ("", "open", "drive", "tap", "stop", "close")
_TERMINAL = {"control_invalid", "control_session", "control_expired"}
_ACTIONS = {
    "interact": (1, 60), "attack": (2, 35), "parry": (3, 55),
    "dodge": (4, 55), "skill": (5, 40), "ultimate": (6, 40),
    "jump": (7, 80), "interrupt": (8, 600), "gait": (9, 60),
}
_MAX_UINT = 2**32 - 1
_MS = 1_000_000
_SECOND = 1_000_000_000


def _bounded(value, low, high):
    return type(value) is int and low <= value <= high


def _unsent(operation, reason):
    return TargetRuntimeError("desktop_control_unavailable", reason,
                              {"operation": operation, "submitted": False, "applied": False})


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate receipt field.")
    return result


def _invalid_number(value):
    raise ValueError("Invalid JSON number.")


def _receive(pipe, size, deadline):
    data = bytearray()
    while len(data) < size:
        if monotonic_ns() >= deadline:
            raise TimeoutError("Missing control receipt.")
        remaining = size - len(data)
        block = bridge_io._transfer(pipe, remaining, deadline / _SECOND)
        if not block or len(block) > remaining:
            raise ValueError("Incomplete control receipt.")
        data.extend(block)
    return bytes(data)


class DesktopControl:
    """One explicitly opened, serial command stream bound to a fixed host and game."""

    def __init__(self, host_pid, game_pid, generation):
        if (not _bounded(host_pid, 1, _MAX_UINT) or not _bounded(game_pid, 1, _MAX_UINT)
                or host_pid == game_pid or not _bounded(generation, 1, _MAX_UINT)):
            raise ValueError("Expected distinct desktop and game PIDs and a valid generation.")
        self._host, self._game, self._generation = host_pid, game_pid, generation
        self._lock = Lock()
        self._started = False
        self._pipe = None
        self._seq = 0

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _disconnect(self):
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            try:
                pipe.Close()
            except Exception:
                # Handle disposal must not change a known or uncertain outcome.
                pass

    def open(self):
        with self._lock:
            if self._started:
                raise _unsent("open", "This desktop control session cannot be reopened.")
            self._started = True
            try:
                # _open checks the OS-reported server PID on this exact handle.
                self._pipe = bridge_io._open(self._host, "desktop_control", prefix=_PREFIX, wait_ms=0)
            except TargetRuntimeError as exc:
                raise TargetRuntimeError(exc.code, exc.message,
                                         dict(exc.detail, operation="open", submitted=False, applied=False)) from exc
            except (OSError, pywintypes.error) as exc:
                raise _unsent("open", "Could not open the desktop control host.") from exc
            try:
                return self._send(_OPEN, monotonic_ns(), 1500)
            except BaseException:
                self._disconnect()
                raise

    def drive(self, right=0, forward=0, pitch=0, yaw=0, *, sprint=False, ttl_ms=150):
        axes = right, forward, pitch, yaw
        if (type(sprint) is not bool or not _bounded(ttl_ms, 1, 150)
                or any(type(v) not in (int, float) or not -1 <= v <= 1 for v in axes)
                or hypot(right, forward) > 1):
            raise ValueError("Expected normalized drive axes, a sprint flag and a 1–150 ms lifetime.")
        if sprint and not any(_XY.unpack(_XY.pack(right, forward))):
            raise ValueError("Sprint requires nonzero translation on the wire.")
        issued = monotonic_ns()
        with self._lock:
            return self._send(_DRIVE, issued, ttl_ms, flags=int(sprint), axes=axes)

    def tap(self, action: str, *, hold_ms=None, ttl_ms=150):
        if type(action) is not str or action not in _ACTIONS or not _bounded(ttl_ms, 1, 150):
            raise ValueError("Expected a known action and a 1–150 ms lifetime.")
        number, default = _ACTIONS[action]
        hold = default if hold_ms is None else hold_ms
        if not _bounded(hold, 1, 600 if action == "interrupt" else 150):
            raise ValueError("Invalid action duration.")
        issued = monotonic_ns()
        with self._lock:
            return self._send(_TAP, issued, ttl_ms, action=number, hold=hold)

    def stop(self):
        with self._lock:
            return self._send(_STOP, monotonic_ns(), 1500)

    def close(self):
        """Release once. A detached session has no new host receipt to return."""
        with self._lock:
            self._started = True
            if self._pipe is None:
                return None
            try:
                return self._send(_CLOSE, monotonic_ns(), 1500)
            finally:
                self._disconnect()

    def _receipt(self, seq, deadline):
        header = _receive(self._pipe, _REPLY.size, deadline)
        magic, host, game, generation, number, size = _REPLY.unpack(header)
        if ((magic, host, game, generation, number) != (b"SCA1", self._host, self._game, self._generation, seq)
                or not 1 <= size <= 4096):
            raise ValueError("Mismatched control receipt.")
        body = _receive(self._pipe, size, deadline)
        result = json.loads(body.decode("utf8"), object_pairs_hook=_object, parse_constant=_invalid_number)
        if (not isinstance(result, dict) or type(result.get("ok")) is not bool
                or type(result.get("seq")) is not int or result["seq"] != seq
                or not isinstance(result.get("code"), str) or "applied" not in result
                or result["applied"] is not None and type(result["applied"]) is not bool):
            raise ValueError("Invalid control receipt.")
        return result

    def _send(self, op, issued, ttl, *, flags=0, axes=(0, 0, 0, 0), action=0, hold=0):
        operation = _OPS[op]
        if self._pipe is None:
            raise _unsent(operation, "No open desktop control session.")
        if self._seq >= _MAX_UINT:
            self._disconnect()
            raise _unsent(operation, "Desktop control sequence exhausted.")
        seq = self._seq + 1
        deadline = issued + ttl * _MS
        if monotonic_ns() >= deadline:
            raise _unsent(operation, "Control expired while waiting for an earlier request.")
        frame = _REQUEST.pack(b"SCI1", 1, op, self._game, self._generation, seq, flags,
                              issued, deadline, *axes, action, hold)
        # Tap admission is just as short as drive admission. The release receipt
        # can arrive after the hold, including a long interrupt press.
        ack_deadline = deadline + ((hold + 150) * _MS if op == _TAP else 0)
        if op != _OPEN:
            bridge_io._mark_write(self._game, 1)
        try:
            if monotonic_ns() >= deadline:
                raise _unsent(operation, "Control expired before submission.")
            self._seq = seq
            try:
                if bridge_io._transfer(self._pipe, frame, deadline / _SECOND, write=True) != len(frame):
                    raise ValueError("Incomplete control write.")
                result = self._receipt(seq, ack_deadline)
            except BaseException as exc:
                self._disconnect()
                if not isinstance(exc, Exception):
                    raise
                raise TargetRuntimeError(
                    "input_result_unknown", "Control receipt lost. Do not resend.",
                    dict(operation=operation, submitted=True, applied=None, seq=seq, cause=str(exc)),
                ) from exc
            if result["ok"] and result["applied"] is True:
                return result
            detail = dict(result, operation=operation, submitted=True)
            if not result["ok"] and result["applied"] is False:
                # The host closes on a framing rejection or failed Stop. Never
                # overwrite its explicit refusal by writing Close to a dead pipe.
                if op == _STOP or result["code"] in _TERMINAL:
                    self._disconnect()
                raise TargetRuntimeError("desktop_control_rejected", "Desktop host rejected the request.", detail)
            self._disconnect()
            raise TargetRuntimeError("input_result_unknown", "Unconfirmed control. Do not resend.", detail)
        finally:
            if op != _OPEN:
                bridge_io._mark_write(self._game, -1)
