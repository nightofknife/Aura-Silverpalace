"""Coordinate the 20 Hz PC forward controller and its single background observer."""
from __future__ import annotations

from threading import Event
from time import monotonic


def next_forward_read(started_ms, now_ms, period_ms, *, duplicate):
    """Keep one interval between read starts. Never replay missed commands."""
    # A duplicate cannot renew the previous input. Query for a changed game
    # clock promptly instead of spending another full period without feedback.
    gap = min(period_ms, 10.) if duplicate else period_ms
    return max(started_ms + gap, now_ms)


class ObservationSlots:
    """One-way wakeups for the environment worker. Never block the input owner.

    A bridge services one request at a time. Prefer to read the environment
    after the controller has sent its axes, approximately every other tick.
    Coalesce wakeups. Never give a late worker a queue of overdue reads.
    """
    def __init__(self, *, clock=monotonic, frames=None):
        self.frames = frames
        self._clock = clock
        self._pulse = Event()
        self._window = None
        self._closed = False

    def offer(self, available_ms):
        now = self._clock()
        self._window = (now, now + max(0., available_ms) / 1000)
        self._pulse.set()

    def close(self):
        self._closed = True
        if self.frames is not None:
            self.frames.close()
        self._pulse.set()

    def _ready(self, previous, now):
        # During warmup, before the first control, maintain the normal 10 Hz rate.
        slot = self._window
        if slot is None:
            return now >= previous + .100
        opened, until = slot
        # Short or missed windows cannot indefinitely starve collision reads.
        # Stay well inside the 320 ms observation lifetime and always use the
        # actual query start for freshness checks, including after a delay.
        if now >= previous + .155:
            return True
        if opened <= previous or now < previous + .080:
            return False
        if until - now >= .016:
            return True
        return now >= previous + .110 and now - opened <= .005

    def wait(self, previous):
        while True:
            self._pulse.clear()
            if self._closed:
                return False
            now = self._clock()
            if self._ready(previous, now):
                return True
            due = previous + (.100 if self._window is None else .155)
            self._pulse.wait(max(0., due - now))
