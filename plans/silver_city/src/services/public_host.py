"""Windows PC host protocol v1. A session is pinned to a game, a pipe server and one scene."""
from __future__ import annotations

import json
import struct
from math import isfinite
from threading import RLock
from time import monotonic
from uuid import uuid4

import pywintypes
import win32con
import win32file
import win32pipe

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .bridge_io import _transfer

_PIPE = r"\\.\pipe\AuraHost"
_MAX = 1024 * 1024
SCHEMA_VERSION = "2026-12-29.33"
# Older hosts still serve navigation and combat without the optional timeline.
SUPPORTED_SCHEMAS = ("2026-12-27.22", "2026-12-27.23", "2026-12-27.24", "2026-12-27.25",
                     "2026-12-27.26", "2026-12-27.27", "2026-12-27.28", "2026-12-27.29", "2026-12-27.30",
                     "2026-12-28.31", "2026-12-28.32", SCHEMA_VERSION)
_WRITES = frozenset(("control.start", "control.update", "control.stop", "input.tap", "training.act",
                     "coffee.act", "red_vine.act", "ui.activate"))


def controlled_world(sample, scene, player):
    """A fresh, playable main-world observation from one host batch."""
    return (0 <= sample.get("sample_age_ms", -1) <= 150
            and scene.get("map") == "SP_OW_Main" and scene.get("world_state") == 1
            and scene.get("paused") is False and scene.get("in_combat") is False
            and player.get("grounded") is True and player.get("player_controlled") is True
            and player.get("cursor_visible") is False and player.get("move_input_ignored") is False)


def _invalid_number(_):
    raise ValueError("Non-finite host number.")


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Repeated host field.")
    return value


def _read_exact(pipe, n, deadline):
    data = bytearray()
    while len(data) < n:
        if monotonic() >= deadline:
            raise TimeoutError("Public host response timed out.")
        part = _transfer(pipe, n - len(data), deadline)
        if not part or len(part) > n - len(data):
            raise ValueError("Truncated host response.")
        data.extend(part)
    return bytes(data)


class PublicHost:
    """One bounded request at a time. No reconnect, input retry, legacy fallback, or launch."""

    def __init__(self, game_pid, host_pid):
        if (any(type(n) is not int or not 0 < n < 2**32 for n in (game_pid, host_pid))
                or game_pid == host_pid):
            raise ValueError("Expected two distinct Windows PIDs.")
        self.game_pid, self.pid = game_pid, host_pid
        self._pipe = self._session = self.epoch = self.info = None
        self._lock = RLock()
        self._started = False
        self._last_sample = None

    def __enter__(self):
        if self._started:
            raise RuntimeError("Host sessions are single use.")
        self._started = True
        try:
            self._pipe = win32file.CreateFile(
                _PIPE, win32con.GENERIC_READ | win32con.GENERIC_WRITE, 0, None, win32con.OPEN_EXISTING,
                win32con.FILE_FLAG_OVERLAPPED | win32con.SECURITY_SQOS_PRESENT, None)
            if win32pipe.GetNamedPipeServerProcessId(self._pipe) != self.pid:
                raise TargetRuntimeError("public_host_changed", "The named pipe belongs to a different host.")
            data = self.request("session.open", {"pid": self.game_pid}, timeout=.8)
            if data.get("schema_version") not in SUPPORTED_SCHEMAS:
                raise TargetRuntimeError("public_host_changed", "需要当前版本的 PC 宿主。",
                                         {"expected": SCHEMA_VERSION, "actual": data.get("schema_version")})
            if (data.get("protocol") != 1 or data.get("game_pid") != self.game_pid
                    or data.get("host_pid") != self.pid or not isinstance(data.get("session_id"), str)
                    or not data["session_id"] or type(data.get("scene_epoch")) is not int
                    or data["scene_epoch"] <= 0 or data.get("scene_epoch_valid") is not True
                    or data.get("read_ready") is not True):
                raise TargetRuntimeError("public_host_not_ready", "No ready session for this game.",
                                         {"reason": (data.get("reason") or {}).get("code")})
            self._session = data["session_id"]
            self.epoch = data["scene_epoch"]
            self.info = data
            return self
        except (pywintypes.error, OSError) as exc:
            self.close()
            raise TargetRuntimeError("public_host_unavailable", "Cannot open the PC host.",
                                     {"winerror": getattr(exc, "winerror", None)}) from exc
        except BaseException:
            self.close()
            raise

    def _disconnect(self):
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.Close()

    def close(self):
        with self._lock:
            try:
                if self._pipe is not None and self._session:
                    self.request("session.close", {}, timeout=.3)
            finally:
                self._disconnect()

    def __exit__(self, exc_type, exc, tb):
        try:
            self.close()
        except (TargetRuntimeError, OSError, pywintypes.error):
            if exc_type is None:
                raise

    def request(self, method, params, *, timeout=.25):
        with self._lock:
            return self._request(method, params, timeout)

    def _request(self, method, params, timeout):
        if self._pipe is None:
            raise TargetRuntimeError("public_host_closed", "The host connection is closed.")
        write = method in _WRITES
        if not write and method not in ("session.open", "session.status", "session.close", "data.batch",
                                         "training.read", "coffee.read", "red_vine.read"):
            raise ValueError("Unsupported host method.")
        maximum = 7 if method == "coffee.act" and params.get("op") in ("start_daily", "start_peak", "heat") else 2
        if method == "red_vine.act" and params.get("op") in ("nav_start", "nav_resume", "nav_exit", "nav_skip"):
            maximum = 7
        if not isfinite(timeout) or not 0 < timeout <= maximum:
            raise ValueError("Invalid host timeout.")
        rid = uuid4().hex
        msg = dict(v=1, id=rid, client_id="silver-walker", method=method, params=params)
        if self._session:
            msg.update(session_id=self._session, epoch=self.epoch)
        raw = json.dumps(msg, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > _MAX:
            raise ValueError("Oversized host request.")
        packet = struct.pack("<I", len(raw)) + raw
        deadline = monotonic() + timeout
        try:
            if _transfer(self._pipe, packet, deadline, write=True) != len(packet):
                raise ValueError("Incomplete host request.")
            length, = struct.unpack("<I", _read_exact(self._pipe, 4, deadline))
            if not 0 < length <= _MAX:
                raise ValueError("Invalid host packet length.")
            reply = json.loads(_read_exact(self._pipe, length, deadline).decode(),
                               object_pairs_hook=_unique, parse_constant=_invalid_number)
            if (not isinstance(reply, dict) or reply.get("id") != rid or reply.get("v") != 1
                    or type(reply.get("ok")) is not bool):
                raise ValueError("Missing matching PC host receipt.")
            if not reply["ok"]:
                error = reply.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                unknown = write and (not code or "UNKNOWN" in str(code))
                raise TargetRuntimeError("input_result_unknown" if unknown else "public_host_rejected",
                                         "Public host did not confirm the request.",
                                         {"operation": method, "reason": code, "request_id": rid})
            result = reply.get("value")
            if not isinstance(result, dict):
                raise ValueError("Unexpected host result.")
            if method == "data.batch":
                return self._batch(reply.get("sample"), result, len(params["items"]))
            if method == "session.status":
                if (result.get("game_pid") != self.game_pid or result.get("host_pid") != self.pid
                        or result.get("session_id") != self._session or result.get("scene_epoch") != self.epoch
                        or result.get("scene_epoch_valid") is not True):
                    raise TargetRuntimeError("public_host_changed", "The bound PC session changed.")
            # Never store bearer receipts in drive logs or exception details.
            return result
        except (ValueError, TypeError, pywintypes.error, OSError) as exc:
            self._disconnect()
            raise TargetRuntimeError("input_result_unknown" if write else "public_host_unavailable",
                                     "Lost or malformed PC host response.",
                                     {"operation": method, "request_id": rid}) from exc

    def _batch(self, sample, data, count):
        rows = data.get("items")
        if (data.get("all_ok") is not True or not isinstance(rows, list) or len(rows) != count
                or not all(isinstance(row, dict) and row.get("ok") is True
                           and isinstance(row.get("value"), dict) for row in rows)):
            raise TargetRuntimeError("public_sample_incomplete", "Incomplete host observation.")
        if (not isinstance(sample, dict) or sample.get("game_pid") != self.game_pid
                or sample.get("scene_epoch") != self.epoch or type(sample.get("sample_seq")) is not int
                or self._last_sample is not None and sample["sample_seq"] <= self._last_sample):
            raise TargetRuntimeError("public_sample_changed", "The sample belongs to a different scene or sequence.")
        self._last_sample = sample["sample_seq"]
        return sample, [row["value"] for row in rows]

    def read(self, *methods):
        return self.request("data.batch", {"items": [{"method": name, "args": {}} for name in methods]})
