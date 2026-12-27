"""One local Windows publisher, any number of independent read-only clients.

Pass the JSON descriptor over the application's trusted control channel. Each
publication is a self-contained byte string. A reader never pins a slot. If
the publisher laps it while copying, it retries a bounded number of times.
"""
import _winapi as win
from contextlib import ExitStack, closing
import ctypes
from dataclasses import dataclass
import math
import os
import re
import secrets
from struct import Struct
from threading import Lock
from time import monotonic_ns
from weakref import finalize
from zlib import crc32

import pywintypes
import win32api
import win32con
import win32event
import win32process
import win32security


_VERSION = 1
_LIMIT = 16 * 1024 * 1024
_MAX_SEQ = 2**64 - 1
_SLOTS = 3
_IDENTITY = Struct("<4sIIIQ16s")  # magic, version, capacity, owner PID, birth ms, generation
_CURSOR = Struct("<QI")           # committed sequence and slot
_META = Struct("<QQI")            # sequence, sampling clock (ns), payload length
_CHECK = Struct("<I")             # CRC32 of metadata and payload
_PREFIX = _IDENTITY.size + _CURSOR.size
_OVERHEAD = _META.size + _CHECK.size


@dataclass(frozen=True, slots=True)
class SharedFrame:
    data: bytes
    seq: int
    sampled_ns: int


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _birth_ms(process):
    return int(win32process.GetProcessTimes(process)["CreationTime"].timestamp() * 1000)


def _user_access(rights):
    # Only the originating account may open another handle, and only to read.
    with closing(win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    acl = win32security.ACL()
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, rights, sid)
    sd = win32security.SECURITY_DESCRIPTOR()
    sd.SetSecurityDescriptorDacl(True, acl, False)
    return sd


class _Attributes(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("descriptor", ctypes.c_void_p), ("inherit", ctypes.c_int32)]


def _create_mapping(name, size):
    sd = ctypes.create_string_buffer(bytes(_user_access(win.FILE_MAP_READ)))
    attrs = _Attributes(ctypes.sizeof(_Attributes), ctypes.addressof(sd), 0)
    handle = win.CreateFileMapping(win.INVALID_HANDLE_VALUE, ctypes.addressof(attrs),
                                   win.PAGE_READWRITE, 0, size, name)
    if win.GetLastError() == win.ERROR_ALREADY_EXISTS:
        win.CloseHandle(handle)
        raise FileExistsError(name)
    return handle


def _create_event(name):
    attrs = pywintypes.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle = False
    attrs.SECURITY_DESCRIPTOR = _user_access(win32con.SYNCHRONIZE)
    event = win32event.CreateEvent(attrs, True, False, name)
    if win32api.GetLastError() == win.ERROR_ALREADY_EXISTS:
        event.Close()
        raise FileExistsError(name)
    return event


class _Channel:
    def _open(self, descriptor, *, create):
        d = dict(descriptor)
        if (not _integer(d.get("version"), _VERSION, _VERSION)
                or not _integer(d.get("capacity"), 1, _LIMIT)
                or not _integer(d.get("pid"), 1, 2**32 - 1)
                or not _integer(d.get("birth_ms"), 1, _MAX_SEQ)
                or not isinstance(d.get("generation"), str)
                or not re.fullmatch("[0-9a-f]{32}", d["generation"])):
            raise ValueError("Invalid shared snapshot descriptor.")
        self._lock = Lock()
        self._seq = self._sampled_ns = 0
        self._capacity = d["capacity"]
        self._stride = _OVERHEAD + self._capacity
        self._identity = _IDENTITY.pack(b"ASNP", _VERSION, self._capacity, d["pid"],
                                        d["birth_ms"], bytes.fromhex(d["generation"]))
        size = _PREFIX + self._stride * _SLOTS
        name = "Local\\AuraSnapshot_" + d["generation"]
        with ExitStack() as stack:
            handle = (_create_mapping(name, size) if create
                      else win.OpenFileMapping(win.FILE_MAP_READ, False, name))
            stack.callback(win.CloseHandle, handle)
            access = win.FILE_MAP_WRITE if create else win.FILE_MAP_READ
            self._addr = win.MapViewOfFile(handle, access, 0, 0, size)
            stack.callback(win.UnmapViewOfFile, self._addr)
            if create:
                ctypes.memmove(self._addr, self._identity, _IDENTITY.size)
            else:
                if ctypes.string_at(self._addr, _IDENTITY.size) != self._identity:
                    raise ValueError("Shared snapshot identity mismatch.")
                # Existing views can outlive a crashed publisher. Check the
                # process object as well as its incarnation in case of PID reuse.
                rights = win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
                self._owner = win32api.OpenProcess(rights, False, d["pid"])
                stack.callback(self._owner.Close)
                if _birth_ms(self._owner) != d["birth_ms"]:
                    raise ValueError("Shared snapshot owner changed.")
            self._ready = []
            for index in range(_SLOTS):
                key = f"{name}_ready{index}"
                event = (_create_event(key) if create
                         else win32event.OpenEvent(win32con.SYNCHRONIZE, False, key))
                stack.callback(event.Close)
                if create:
                    stack.callback(win32event.ResetEvent, event)
                self._ready.append(event)
            self._release = finalize(self, stack.pop_all().close)

    def close(self):
        with self._lock:
            self._release()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class SharedPublisher(_Channel):
    """Create a fresh stream generation. Sequence numbers start at one."""

    def __init__(self, *, capacity=65536):
        self._descriptor = dict(version=_VERSION, capacity=capacity, pid=os.getpid(),
                                birth_ms=_birth_ms(win32api.GetCurrentProcess()),
                                generation=secrets.token_hex(16))
        self._open(self._descriptor, create=True)
        self._slot = -1

    @property
    def descriptor(self):
        return self._descriptor.copy()

    def invalidate(self):
        """Revoke the current publication without resetting the sequence."""
        with self._lock:
            if self._release.alive and self._slot >= 0:
                win32event.ResetEvent(self._ready[self._slot])

    def publish(self, data: bytes, *, seq: int, sampled_ns: int) -> bool:
        with self._lock:
            if not self._release.alive:
                raise ValueError("Shared publisher is closed.")
            if type(data) is not bytes or len(data) > self._capacity:
                raise ValueError("Expected a bounded immutable payload.")
            if (not _integer(seq, self._seq + 1, _MAX_SEQ)
                    or not _integer(sampled_ns, max(1, self._sampled_ns), monotonic_ns())):
                raise ValueError("Invalid or regressing snapshot sequence or time.")
            index = (self._slot + 1) % _SLOTS
            dest = self._addr + _PREFIX + index * self._stride
            meta = _META.pack(seq, sampled_ns, len(data))
            head = meta + _CHECK.pack(crc32(data, crc32(meta)))
            # Reset only the inactive slot being reused. A global ready flag
            # would drop reads racing the commit, even at modest sample rates.
            win32event.ResetEvent(self._ready[index])
            ctypes.memmove(dest, head, _OVERHEAD)
            ctypes.memmove(dest + _OVERHEAD, data, len(data))
            win32event.SetEvent(self._ready[index])
            cursor = _CURSOR.pack(seq, index)
            ctypes.memmove(self._addr + _IDENTITY.size, cursor, _CURSOR.size)
            self._slot, self._seq, self._sampled_ns = index, seq, sampled_ns
            return True


class SharedReader(_Channel):
    """Join an existing stream, even from a separately launched process."""

    def __init__(self, descriptor):
        self._open(descriptor, create=False)

    def _available(self, index):
        # A signalled process (owner exited) wins over a signalled frame.
        return (win32event.WaitForMultipleObjects((self._owner, self._ready[index]), False, 0)
                == win32event.WAIT_OBJECT_0 + 1)

    def latest(self, *, max_age_ms=None, after_seq=0) -> SharedFrame | None:
        """Read only a complete current frame. No falling back to an older slot."""
        if not _integer(after_seq, 0, _MAX_SEQ):
            raise ValueError("Invalid snapshot sequence.")
        if max_age_ms is not None and (type(max_age_ms) not in (int, float) or max_age_ms < 0
                                      or type(max_age_ms) is float and not math.isfinite(max_age_ms)):
            raise ValueError("Invalid snapshot age.")
        with self._lock:
            if not self._release.alive:
                return None
            for _ in range(3):
                directory = ctypes.string_at(self._addr, _PREFIX)
                if not directory.startswith(self._identity):
                    return None
                seq, index = _CURSOR.unpack_from(directory, _IDENTITY.size)
                if seq <= after_seq or seq < self._seq or index >= _SLOTS:
                    return None
                if not self._available(index):
                    return None
                src = self._addr + _PREFIX + index * self._stride
                head = ctypes.string_at(src, _OVERHEAD)
                stored, sampled_ns, length = _META.unpack_from(head)
                if stored != seq or length > self._capacity or sampled_ns < max(1, self._sampled_ns):
                    continue
                data = ctypes.string_at(src + _OVERHEAD, length)
                if directory != ctypes.string_at(self._addr, _PREFIX) or not self._available(index):
                    continue
                if crc32(data, crc32(head[:_META.size])) != _CHECK.unpack_from(head, _META.size)[0]:
                    return None
                age = monotonic_ns() - sampled_ns
                if age < 0 or (max_age_ms is not None and age > max_age_ms * 1_000_000):
                    return None
                self._seq, self._sampled_ns = seq, sampled_ns
                return SharedFrame(data, seq, sampled_ns)
            return None
