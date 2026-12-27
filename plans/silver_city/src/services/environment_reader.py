"""Bound read-only access to the PC client's nearby moving collision components."""

from __future__ import annotations

from math import isfinite
from threading import Lock
from time import monotonic

from .environment_query import NearbyQuery
from .environment_scene import SCHEMA, SceneError, decode_scene
from .environment_tracking import ColliderTracker

_REQUEST = object()


def _bind(pid):
    from . import bridge_io
    from .info_hook_backend import HookInfoController
    from .tab_hook_backend import find_game_pids

    pids = find_game_pids()
    if pid is None:
        if len(pids) != 1:
            raise SceneError("target_ambiguous" if pids else "target_not_running")
        pid = pids[0]
    if type(pid) is not int or pid not in pids:
        raise SceneError("target_invalid")
    return pid, HookInfoController(pid=pid).version, bridge_io.exchange


class EnvironmentReader:
    """Explicit observations only. Never selects a replacement client or starts a service."""

    def __init__(self, pid=None, *, query=None, timeout_ms=250, max_age_ms=150):
        self.query = NearbyQuery() if query is None else query
        if type(self.query) is not NearbyQuery:
            raise ValueError("Expected a NearbyQuery.")
        self._command = self.query.command(timeout_ms)
        if type(max_age_ms) is not int or not 10 <= max_age_ms <= 2000:
            raise ValueError("Expected max_age_ms in [10, 2000].")
        self._timeout_ms = timeout_ms
        self.max_age_ms = max_age_ms
        self.pid, self.version, self._exchange = _bind(pid)
        self.generation = None
        self._tracker = ColliderTracker()
        self._writer = Lock()
        self._published = (0, None, None, self._unusable("not_sampled"))

    @property
    def command(self):
        """Bounded read-only request for a shared collector."""
        return self._command

    def _request(self, data, operation):
        try:
            return self._exchange(
                self.pid,
                data,
                operation=operation,
                kind="environment",
                timeout_ms=self._timeout_ms + 100,
                mutating=False,
            )
        except (OSError, RuntimeError) as exc:
            raise SceneError(getattr(exc, "code", "environment_unavailable")) from exc

    def _read(self, started, status, result):
        if status is _REQUEST:
            status = self._request(b"STATUS\n", "status")
        if not isinstance(status, dict) or status.get("ok") is not True:
            raise SceneError("status_failed")
        payload, generation = status.get("payload"), status.get("generation")
        if (
            status.get("pid") != self.pid
            or not isinstance(payload, dict)
            or payload.get("id") != "silver_city"
            or type(generation) is not int
            or generation < 0
        ):
            raise SceneError("incompatible_service")
        if status.get("lua_ready") is not True:
            raise SceneError("scene_unavailable")
        self.generation = generation
        if result is _REQUEST:
            result = self._request(self._command, "nearby_colliders")
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise SceneError("nearby_colliders_failed")
        if result.get("pid", self.pid) != self.pid or result.get("generation", generation) != generation:
            raise SceneError("session_changed")
        raw = result.get("result")
        scene = decode_scene(raw, self.query)
        if (monotonic() - started) * 1000 > self.max_age_ms:
            raise SceneError("delayed_sample")
        return self._tracker.update(scene, session=(self.pid, self.version, generation)), raw

    @staticmethod
    def _unusable(code):
        stale = code in ("paused", "clock_not_advanced", "clock_reset", "delayed_sample", "expired")
        return {
            "schema": SCHEMA,
            "quality": "stale" if stale else "unavailable",
            "issues": [code],
            "components": None,
            "vehicles": None,
            "coverage": None,
            "player": None,
            "game_s": None,
        }

    def read(self):
        """Read one current frame. Invalid observations carry components=None, never []."""
        return self.read_with_payload()[0]

    def read_with_payload(self):
        """Also return the exact source text for a valid current observation."""
        with self._writer:
            return self._publish(monotonic(), _REQUEST, _REQUEST)

    def accept(self, status, reply, *, started):
        """Consume an ordered shared read without issuing another bridge call.

        The collector supplies the original monotonic request start, in seconds.
        """
        with self._writer:
            if type(started) not in (int, float) or not isfinite(started) or started > monotonic():
                raise ValueError("Expected a monotonic request start time.")
            if self._published[1] is not None and started < self._published[1]:
                raise SceneError("out_of_order_sample")
            return self._publish(started, status, reply)[0]

    def _publish(self, started, status, result):
        try:
            scene, raw = self._read(started, status, result)
        except SceneError as exc:
            if str(exc) != "clock_not_advanced":
                self._tracker.reset()
            scene, raw = self._unusable(str(exc)), None
        # Publish the timestamp and the frame together, so an in-flight read
        # cannot refresh the apparent age of an earlier observation.
        self._published = (self._published[0] + 1, started, self.generation, scene)
        current = self.latest()
        return current, raw if current["components"] is not None else None

    def latest(self):
        """Return a read-only-by-convention view without waiting for a new observation."""
        seq, started, generation, scene = self._published
        age = (monotonic() - started) * 1000 if started is not None else None
        if scene["components"] is not None and age > self.max_age_ms:
            scene = self._unusable("expired")
        sample = {
            "seq": seq,
            "client_version": self.version,
            "generation": generation,
            "age_ms": round(age, 3) if age is not None else None,
        }
        return {**scene, "sample": sample}
