"""Estimate imminent ground impacts from consecutive, same-object world positions."""
from collections import deque
from math import dist, hypot

from .timeline import vector


def _bodies(sample):
    entries = {}
    for b in sample.bodies:
        if not b.name or b.name in entries:
            return {}  # An ambiguous name cannot identify one trajectory.
        if b.owner != "self" and vector(b.position) and any(b.position):
            entries[b.name] = b
    return entries


def _eta(body, origin, sample, before, dt):
    """Use measured motion only. Some live falling objects report zero velocity."""
    p, q = body.position, sample.player
    vx, vy, vz = ((a-b)/dt for a, b in zip(p, origin))
    if vz >= -150 or hypot(vx, vy, vz) >= 3500:
        return None
    # Use the player's local floor and allow for the centre of the falling body.
    seconds = (p[2] - (q[2] - sample.half_height + 35)) / -vz
    # Look ahead far enough to avoid queuing the next basic attack.
    # The longer prediction may reserve input but cannot initiate a dodge.
    if not .060 <= seconds <= .535:
        return None
    x, y = p[0] - q[0], p[1] - q[1]
    if x*vx + y*vy > 0 or hypot(x, y) > 1000:
        return None
    # Limit self-motion extrapolation in case we stop or turn mid-dodge.
    dx, dy = (q[0] - before[0]) / dt, (q[1] - before[1]) / dt
    if hypot(dx, dy) > 1450:
        return None
    horizon = min(seconds, .12)
    gap = hypot(x + vx*seconds - dx*horizon, y + vy*seconds - dy*horizon)
    if gap <= (400 if seconds <= .210 else 320):
        return round(seconds * 1000)


class LandingTracker:
    """Track one descent per body. The caller owns dodge availability and cooldown."""

    def __init__(self):
        self._paths = {}
        self._answered = set()
        self._last = None
        self.reserve = False

    def reset(self):
        self._paths.clear()
        self._answered.clear()
        self._last = None
        self.reserve = False

    def step(self, frame, previous) -> tuple[str, int] | None:
        self.reserve = False
        now, sample = frame.time_ms, frame.flight
        if (not frame.level.startswith("Dun_") or not previous or not sample or not previous.flight
                or (frame.level, frame.pawn) != (previous.level, previous.pawn)):
            self.reset()
            return None
        dt = now - previous.time_ms
        if self._last == now or dt == 0:
            return None
        if not 0 < dt <= 130:
            self.reset()
            return None
        if self._last != previous.time_ms:
            self.reset()
        self._last = now
        before = _bodies(previous.flight)
        bodies = _bodies(sample)
        self._answered.intersection_update(bodies)
        candidates = []
        paths = {}
        for name, body in bodies.items():
            old = before.get(name)
            if not old or old.owner != body.owner or dist(body.position, old.position) >= 3.5 * dt:
                self._answered.discard(name)
                continue
            path = self._paths.get(name)
            if path is None:
                path = deque(maxlen=16)
            paths[name] = path
            path.append((previous.time_ms, previous.flight.player, old.position))
            while path and now - path[0][0] > 130:
                path.popleft()
            if not path or now - path[0][0] < 55:
                continue
            # Prefer at least 75 ms of travel to average over held game ticks.
            # The first pair can already be sufficient on slower frames.
            at, player, origin = next((v for v in reversed(path) if now - v[0] >= 75), path[0])
            if name in self._answered:
                if body.position[2] - origin[2] > 35:
                    self._answered.discard(name)
                continue
            eta = _eta(body, origin, sample, player, (now-at)/1000)
            if eta is not None:
                self.reserve = True
                if eta <= 210:
                    candidates.append((eta, name))
        self._paths = paths
        if candidates:
            eta, name = min(candidates)
            self._answered.add(name)
            return name, eta
