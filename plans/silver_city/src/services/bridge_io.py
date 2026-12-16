"""Bounded, PID-checked I/O for the local Silver City bridge."""
from contextlib import closing
import json
from time import monotonic, sleep

import pywintypes
import win32con
import win32event
import win32file
import win32pipe
import winerror

from ....aura_base.src.platform.contracts import TargetRuntimeError


_MAX_REPLY = 8192
_PIPE_PREFIX = r"\\.\pipe\aura_tab_bridge_"


def _open(pid, kind):
    if type(pid) is not int or pid <= 0:
        raise TargetRuntimeError(f"{kind}_target_invalid", "Missing target PID.")
    deadline = monotonic() + .25
    while True:
        try:
            pipe = win32file.CreateFile(
                f"{_PIPE_PREFIX}{pid}", win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                0, None, win32con.OPEN_EXISTING,
                win32con.FILE_FLAG_OVERLAPPED | win32con.SECURITY_SQOS_PRESENT, None,
            )
            break
        except pywintypes.error as exc:
            # Single-instance server. Only opening a handle may be retried.
            if exc.winerror == winerror.ERROR_PIPE_BUSY and monotonic() < deadline:
                sleep(.005)
                continue
            if exc.winerror == winerror.ERROR_ACCESS_DENIED:
                raise TargetRuntimeError(f"{kind}_access_denied", "Windows denied access to the local bridge.",
                                         {"winerror": exc.winerror}) from exc
            raise TargetRuntimeError(f"{kind}_unavailable", "Bridge unavailable.",
                                     {"winerror": exc.winerror}) from exc
    try:
        if win32pipe.GetNamedPipeServerProcessId(pipe) != pid:
            raise TargetRuntimeError(f"{kind}_target_invalid", "Bridge belongs to a different process.")
    except BaseException:
        pipe.Close()
        raise
    return pipe


def _transfer(pipe, data, deadline, *, write=False):
    ov = pywintypes.OVERLAPPED()
    ov.hEvent = win32event.CreateEvent(None, True, False, None)
    try:
        status, buffer = (win32file.WriteFile if write else win32file.ReadFile)(pipe, data, ov)
        if status == winerror.ERROR_IO_PENDING:
            try:
                remaining = max(0, int((deadline - monotonic()) * 1000))
                if win32event.WaitForSingleObject(ov.hEvent, remaining) != win32event.WAIT_OBJECT_0:
                    raise TimeoutError("Bridge timed out.")
            except BaseException:
                # Complete cancellation before releasing the OVERLAPPED and its buffer.
                win32file.CancelIo(pipe)
                try:
                    win32file.GetOverlappedResult(pipe, ov, True)
                except pywintypes.error:
                    pass
                raise
        size = win32file.GetOverlappedResult(pipe, ov, False)
        return size if write else bytes(buffer[:size])
    finally:
        ov.hEvent.Close()


def exchange(pid, data, *, operation, kind, timeout_ms, mutating):
    """Accept only one encoded line per connection. Never retry a write."""
    if not data.endswith(b"\n") or b"\n" in data[:-1] or b"\r" in data or len(data) > 32768:
        raise ValueError("Expected a single bounded bridge request.")
    sent = False
    try:
        with closing(_open(pid, kind)) as pipe:
            deadline = monotonic() + timeout_ms / 1000
            sent = True
            if _transfer(pipe, data, deadline, write=True) != len(data):
                raise ValueError("Incomplete bridge request.")
            reply = bytearray()
            while not reply.endswith(b"\n"):
                if len(reply) >= _MAX_REPLY or monotonic() >= deadline:
                    raise ValueError("Incomplete bridge response.")
                part = _transfer(pipe, _MAX_REPLY - len(reply), deadline)
                if not part:
                    raise ValueError("Bridge closed before reply.")
                reply.extend(part)
        result = json.loads(reply.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("Expected a JSON object.")
        return result
    except (OSError, pywintypes.error, ValueError, RecursionError) as exc:
        unknown = sent and mutating
        raise TargetRuntimeError(
            "input_result_unknown" if unknown else f"{kind}_unavailable",
            "Bridge did not return a valid reply.", {"operation": operation, "cause": str(exc)},
        ) from exc
