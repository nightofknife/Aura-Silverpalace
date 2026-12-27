"""Version 2 local read-only transport. Never accepts an action or user-supplied code."""
import json
from struct import Struct
from time import monotonic, monotonic_ns

import pywintypes
import winerror

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io, read_queries
from .read_catalog_id import CATALOG
from .read_service import BindingChanged

_PREFIX = r"\\.\pipe\aura_observations_"
_DESKTOP = r"\\.\pipe\AuraSilverReadHost_"
_REQUEST = Struct("<4sIIII")
_REPLY = Struct("<4sIIIII")


class RegisteredReads:
    """One handle owned by the collector. The server has an exact, compiled-in allowlist."""
    def __init__(self, identity, *, desktop_pid=None):
        if desktop_pid is not None and (type(desktop_pid) is not int or desktop_pid <= 0):
            raise ValueError("Invalid desktop reader PID.")
        self.identity = identity
        self._desktop = desktop_pid
        self._pipe = None
        self._known = set()
        self._seq = 0
        self._last = 0.

    def close(self):
        if self._pipe is not None:
            self._pipe.Close()
            self._pipe = None
        self._known.clear()
        self._seq = 0

    def _receive(self, count, deadline, dest):
        while len(dest) < count:
            size = min(count-len(dest), bridge_io.BLOCK_BYTES)
            if monotonic() >= deadline:
                raise TimeoutError("Read channel timed out.")
            chunk = bridge_io._transfer(self._pipe, size, deadline)
            if not chunk or len(chunk) > size:
                raise ValueError("Incomplete read channel record.")
            dest.extend(chunk)

    def read(self, ids, *, extended, timeout_ms=400):
        """Only a busy *unopened* endpoint may return None to select the legacy transport."""
        if monotonic() - self._last > 12 or self._seq >= 0xffffffff:
            self.close()
        number = read_queries.query_id(ids, extended)
        if self._desktop and self._pipe is None:
            self.desktop_status(timeout_ms)
        body = b"" if self._desktop or number in self._known else read_queries.batch(ids, extended)[:-1]
        return self._request(number, body, timeout_ms)

    def desktop_status(self, timeout_ms=400):
        if not self._desktop:
            raise ValueError("Expected a desktop endpoint.")
        meta = self._request(0, b"", timeout_ms)
        if (meta.get("ok") is not True or meta.get("host_pid") != self._desktop
                or meta.get("pid") != self.identity.pid or meta.get("generation") != self.identity.generation
                or meta.get("client_version") != self.identity.client_version or meta.get("catalog") != CATALOG):
            self.close()
            raise BindingChanged("Mismatched desktop host catalog or target.")
        return meta

    def _request(self, number, body, timeout_ms):
        pid, generation = self.identity.pid, self.identity.generation
        opcode = f"observation_{number}" if number else "status"
        if len(body) >= read_queries.MAX_REQUEST:
            raise ValueError("Unregistered observation group.")
        seq = self._seq + 1
        data = _REQUEST.pack(b"SRQ2", generation if number else 0, seq, number, len(body)) + body
        started = monotonic_ns()
        opened = sent = first = received = written = 0
        header, payload = bytearray(), bytearray()
        ok = False
        try:
            if self._pipe is None:
                try:
                    self._pipe = bridge_io._open(self._desktop or pid, "telemetry",
                                                 prefix=_DESKTOP if self._desktop else _PREFIX, wait_ms=0)
                except TargetRuntimeError as exc:
                    if not self._desktop and exc.detail.get("winerror") == winerror.ERROR_PIPE_BUSY:
                        return None
                    raise
            opened = monotonic_ns()
            deadline = monotonic() + timeout_ms / 1000
            written = bridge_io._transfer(self._pipe, data, deadline, write=True)
            if written != len(data):
                raise ValueError("Short observation request.")
            sent = monotonic_ns()
            self._receive(_REPLY.size, deadline, header)
            first = monotonic_ns()
            magic, owner, epoch, sequence, selector, size = _REPLY.unpack(header)
            if (magic, owner, epoch, sequence, selector) != (b"SRP2", pid, generation, seq, number):
                raise BindingChanged("Mismatched observation session or sequence.")
            if not 0 < size <= bridge_io.MAX_REPLY_BYTES:
                raise ValueError("Invalid observation response size.")
            self._receive(size, deadline, payload)
            received = monotonic_ns()
            result = json.loads(payload.decode("utf8"))
            if not isinstance(result, dict):
                raise ValueError("Invalid observation result.")
            self._known.add(number)
            self._seq = seq
            self._last = monotonic()
            ok = True
            return result
        except (OSError, pywintypes.error, ValueError, RecursionError) as exc:
            raise TargetRuntimeError("telemetry_unavailable", "Observation channel disconnected.",
                                     {"operation": opcode, "cause": str(exc)}) from exc
        finally:
            if not ok:
                self.close()
            ended = monotonic_ns()
            opened, sent = opened or ended, sent or ended
            first, received = first or ended, received or ended
            bridge_io._report(bridge_io.Transfer(
                opcode, pid, False, started, ended, written, len(header)+len(payload),
                (opened-started)/1e6, (sent-opened)/1e6, (first-sent)/1e6,
                (received-first)/1e6, (ended-received)/1e6, ok))
