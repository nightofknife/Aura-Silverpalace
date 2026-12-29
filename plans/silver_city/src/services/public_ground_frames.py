"""One live motion request per control tick, with periodic same-frame traffic.

The traffic session is reserved for combined packets so its collision sequence
remains consecutive. The drive owner alone reads both pipes. Expensive scene
decoding and collision prediction still run on the observer thread.
"""
from threading import Condition
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .public_traffic_scene import QUERY

_COMBINED = {"items": [*QUERY["items"][:2], {"method": "camera.get", "args": {}}, QUERY["items"][2]]}


class GroundFrames:
    def __init__(self, host, *, clock=monotonic):
        self.host = host
        self.clock = clock
        self._next = 0.
        self._pending = None
        self._closed = False
        self._ready = Condition()
        self.sent = self.skipped = 0
        self.last_combined = False

    def read(self, drive):
        if (drive is self.host or drive.game_pid != self.host.game_pid
                or drive.pid != self.host.pid or drive.epoch != self.host.epoch
                or drive.info["schema_version"] != self.host.info["schema_version"]):
            raise TargetRuntimeError("motion_target_changed", "Ground sample sessions differ.")
        if self._closed:
            raise TargetRuntimeError("drive_state_lost", "Ground observer has stopped.")
        started = self.clock()
        self.last_combined = started >= self._next
        if not self.last_combined:
            return drive.read("scene.get", "player.get", "camera.get")

        # Never retry a delayed request or re-date a stored motion frame.
        # A busy observer can drop an intermediate collision packet. Its
        # original sample_seq lets SceneDecoder invalidate tracking across gaps.
        meta, rows = self.host.request("data.batch", _COMBINED)
        self._next = started + .090
        with self._ready:
            if self._closed:
                raise TargetRuntimeError("drive_state_lost", "Ground observer has stopped.")
            if self._pending is not None:
                self.skipped += 1
            self.sent += 1
            self._pending = started, meta, [rows[0], rows[1], rows[3]]
            self._ready.notify()
        return meta, rows[:3]

    def take(self):
        with self._ready:
            self._ready.wait_for(lambda: self._closed or self._pending is not None)
            if self._closed:
                return None
            packet, self._pending = self._pending, None
            return packet

    def read_period(self, nominal_ms):
        # At 20 Hz the collision packet takes about 10 ms more than the
        # motion-only packet. Start the next large read a little sooner.
        # Never queue a catch-up read or change a command's lease.
        return 40. if nominal_ms == 50. and not self.last_combined else nominal_ms

    def close(self):
        with self._ready:
            self._closed = True
            self._pending = None
            self._ready.notify_all()
