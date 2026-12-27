"""Bounded, PID-checked I/O for the local Silver City bridge."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from threading import Lock
from time import monotonic, monotonic_ns
from weakref import WeakSet

import pywintypes
import win32con
import win32event
import win32file
import win32pipe
import winerror

from ....aura_base.src.platform.contracts import TargetRuntimeError


BLOCK_BYTES = 16 * 1024
MAX_REPLY_BYTES = 64 * 1024  # Envelope including JSON escaping and the final LF.
_PIPE_PREFIX = r"\\.\pipe\aura_tab_bridge_"
_observers = ContextVar("silver_io_observers", default=())
_writes = {}
_write_lock = Lock()
_readers = WeakSet()


@dataclass(frozen=True, slots=True)
class Transfer:
    operation: str
    pid: int
    mutating: bool
    started_ns: int
    finished_ns: int
    request_bytes: int
    reply_bytes: int
    open_ms: float
    write_ms: float
    response_ms: float  # Includes server work, waiting for the game thread and the first block.
    tail_ms: float
    decode_ms: float
    ok: bool


@contextmanager
def trace_io(observer):
    """Collect timings in the current execution context. Never record query text or data."""
    token = _observers.set((*_observers.get(), observer))
    try:
        yield
    finally:
        _observers.reset(token)


def write_fence(pid):
    """Only acquisitions started after a completed write can confirm that write."""
    with _write_lock:
        return _writes.get(pid, (0, 0))


def register_reader(service):
    with _write_lock:
        _readers.add(service)


def _mark_write(pid, delta):
    with _write_lock:
        _writes[pid] = monotonic_ns(), _writes.get(pid, (0, 0))[1] + delta
        readers = tuple(_readers)
    for reader in readers:
        if reader.identity.pid == pid and not reader.closed:
            try:
                reader.revoke_exports()
            except Exception:
                # A closing observer must not suppress a release or change the
                # outcome of an input. The monotonic write fence remains set.
                pass


def _open(pid, kind, *, prefix=None, wait_ms=250):
    if type(pid) is not int or pid <= 0:
        raise TargetRuntimeError(f"{kind}_target_invalid", "Missing target PID.")
    if prefix is None:
        prefix = _PIPE_PREFIX
    deadline = monotonic() + wait_ms / 1000
    while True:
        try:
            pipe = win32file.CreateFile(
                f"{prefix}{pid}", win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                0, None, win32con.OPEN_EXISTING,
                win32con.FILE_FLAG_OVERLAPPED | win32con.SECURITY_SQOS_PRESENT, None,
            )
            break
        except pywintypes.error as exc:
            # Single-instance server. Only opening a handle may be retried.
            if exc.winerror == winerror.ERROR_PIPE_BUSY:
                left = int((deadline - monotonic()) * 1000)
                if left > 0:
                    try:
                        win32pipe.WaitNamedPipe(f"{prefix}{pid}", left)
                    except pywintypes.error as wait_error:
                        if wait_error.winerror != winerror.ERROR_SEM_TIMEOUT:
                            raise TargetRuntimeError(f"{kind}_unavailable", "Bridge disconnected.",
                                                     {"winerror": wait_error.winerror}) from wait_error
                    else:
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


def _report(event):
    for observer in _observers.get():
        try:
            observer(event)
        except Exception:
            # Diagnostics must never turn a committed action into a retry.
            pass


def exchange(pid, data, *, operation, kind, timeout_ms, mutating):
    """Accept only one encoded line per connection. Never retry a write."""
    if not data.endswith(b"\n") or b"\n" in data[:-1] or b"\r" in data or len(data) > 32768:
        raise ValueError("Expected a single bounded bridge request.")
    sent = decoded = False
    observers = _observers.get()
    started = monotonic_ns()
    opened = written = first = received = written_count = 0
    reply = bytearray()
    try:
        with closing(_open(pid, kind)) as pipe:
            opened = monotonic_ns()
            deadline = monotonic() + timeout_ms / 1000
            if mutating:
                _mark_write(pid, 1)
            sent = True
            written_count = _transfer(pipe, data, deadline, write=True)
            if written_count != len(data):
                raise ValueError("Incomplete bridge request.")
            written = monotonic_ns()
            while not reply.endswith(b"\n"):
                if len(reply) >= MAX_REPLY_BYTES or monotonic() >= deadline:
                    raise ValueError("Incomplete bridge response.")
                size = min(BLOCK_BYTES, MAX_REPLY_BYTES - len(reply))
                part = _transfer(pipe, size, deadline)
                if not first:
                    first = monotonic_ns()
                if not part or len(part) > size:
                    raise ValueError("Bridge closed before reply.")
                reply.extend(part)
                if b"\n" in part[:-1]:
                    raise ValueError("Multiple bridge replies.")
            received = monotonic_ns()
        result = json.loads(reply.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("Expected a JSON object.")
        decoded = True
        return result
    except (OSError, pywintypes.error, ValueError, RecursionError) as exc:
        unknown = sent and mutating
        raise TargetRuntimeError(
            "input_result_unknown" if unknown else f"{kind}_unavailable",
            "Bridge did not return a valid reply.", {"operation": operation, "cause": str(exc)},
        ) from exc
    finally:
        if sent and mutating:
            _mark_write(pid, -1)
        if observers:
            finished = monotonic_ns()
            opened, written = opened or finished, written or finished
            first, received = first or finished, received or finished
            event = Transfer(operation, pid, mutating, started, finished, written_count,
                             len(reply), (opened-started)/1e6, (written-opened)/1e6,
                             (first-written)/1e6, (received-first)/1e6, (finished-received)/1e6, decoded)
            _report(event)
