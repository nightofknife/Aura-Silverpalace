"""Track observed motion from a warned enemy. No projectile class or attack lookup tables."""
from dataclasses import dataclass
from math import dist, hypot, sqrt

from .timeline import number, vector


@dataclass(frozen=True, slots=True)
class Body:
    name: str
    position: tuple[float, float, float]
    forward: tuple[float, float, float]
    owner: str | None
    radius: float


@dataclass(frozen=True, slots=True)
class FlightSample:
    player: tuple[float, float, float]
    radius: float
    half_height: float
    bodies: tuple[Body, ...]


def flight_sample(timeline, center):
    if (not isinstance(timeline, dict) or timeline.get("available") is not True
            or timeline.get("complete") is not True or not vector(center)):
        return None
    radius, half = timeline.get("player_radius_cm"), timeline.get("player_half_height_cm")
    rows = timeline.get("bodies")
    if (not number(radius) or not number(half) or not 0 < radius <= half <= 500
            or not isinstance(rows, list) or len(rows) > 48):
        return None
    bodies = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("source") != "summon":
            continue
        name, owner = row.get("actor"), row.get("linked_id")
        p, f, r = row.get("position_cm"), row.get("forward"), row.get("radius_cm")
        if (row.get("hidden") is not False or owner == "self" or not isinstance(name, str)
                or not 0 < len(name) <= 96 or not vector(p) or not vector(f) or not .98 <= hypot(*f) <= 1.02
                or r is not None and (not number(r) or not 0 <= r <= 120)):
            continue
        if name in seen:
            return None
        seen.add(name)
        bodies.append(Body(name, tuple(p), tuple(f), owner, r or 0.))
    return FlightSample(tuple(center), radius, half, tuple(bodies))


def _delta(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


@dataclass(frozen=True, slots=True)
class Threat:
    color: str
    start: float
    eta_ms: float | None
    speed: float = 0.


@dataclass
class _Track:
    key: tuple[int, int]
    color: str
    start: float
    born: float
    points: list
    answered: bool


def _source(body, frame, old):
    # The first observed position can be past the muzzle. Reject an
    # ambiguous crossing in a group rather than guessing the firing UID.
    choices = []
    for enemy in frame.enemies:
        key = enemy.uid, enemy.instance
        warning = old.get(key)
        if (not warning or warning.color not in ("yellow", "red") or warning.start is None
                or enemy.warning not in ("none", warning.color) or not enemy.position
                or enemy.height_cm is None or not enemy.health
                or body.owner is not None and body.owner != str(enemy.instance)):
            continue
        origin = (*enemy.position, frame.flight.player[2] + enemy.height_cm)
        rel = _delta(body.position, origin)
        along = _dot(rel, body.forward)
        if (-65 <= along <= 425 and _dot(rel, rel) - along * along <= 160**2
                and dist(origin, frame.flight.player) >= 350):
            choices.append((key, warning))
    if len(choices) == 1:
        return choices[0]


def _arrival(body, sample, prev, dt, velocity):
    # Project against the player's capsule, not the original aim point.
    # Only extrapolate one short input horizon of player movement.
    rel = _delta(body.position, sample.player)
    p_vel = _delta(sample.player, prev.player)
    if hypot(*p_vel) * 1000 > 1450 * dt:
        return None
    radial = _dot(rel[:2], velocity[:2])
    speed2 = _dot(velocity[:2], velocity[:2])
    if speed2 < 450**2 or radial >= 0:
        return None
    horizon = min(.12, -radial / speed2)
    move = tuple(x * horizon * 1000 / dt for x in p_vel)
    x, y, z = _delta(rel, move)
    vx, vy, vz = velocity
    t = -(x * vx + y * vy) / speed2
    radius = sample.radius + body.radius + 32
    lateral2 = (x + vx * t)**2 + (y + vy * t)**2
    if (not 0 < t < .90 or lateral2 > radius**2
            or abs(z + vz * t) > sample.half_height + body.radius):
        return None
    return max(0., t - sqrt(max(0., radius**2 - lateral2) / speed2)) * 1000


class ProjectileTracker:
    """A pooled actor can stay motionless for minutes, jump to a muzzle, then fly.
    Seed at that jump. Never include it in the velocity estimate.
    """

    def __init__(self):
        self.tracks = {}
        self._recent = {}

    def consume(self, key):
        self.tracks = {k: t for k, t in self.tracks.items() if t.key != key}

    def awaiting_launch(self, enemy, now, elapsed):
        # Only defer a fallback estimate on subsequent shots of an observed
        # volley. A different montage or a rush restores normal handling.
        recent = self._recent.get((enemy.uid, enemy.instance))
        return bool(recent and enemy.pose and recent[1] and enemy.pose.montage == recent[1]
                    and enemy.distance_cm >= 740 and 0 < now - recent[0] <= 3200
                    and elapsed < min(610., recent[2] + 40.))

    def step(self, frame, last, warnings):
        now, sample = frame.time_ms, frame.flight
        prev = last.flight if last else None
        old, self.tracks = self.tracks, {}
        if (not sample or not prev or not 0 < now - last.time_ms <= 125
                or last.health != frame.health or last.hits != frame.hits):
            self._recent.clear()
            return {}
        dt = now - last.time_ms
        prior = {b.name: b for b in prev.bodies}
        living = {(e.uid, e.instance): e for e in frame.enemies if e.health}
        self._recent = {k: v for k, v in self._recent.items() if k in living and now - v[0] <= 3200}
        threats = {}
        for b in sample.bodies:
            before = prior.get(b.name)
            track = old.get(b.name)
            step = _delta(b.position, before.position) if before else None
            length = hypot(*step) if step else 0.
            if not track:
                if before and length < 55:
                    continue
                ray = _delta(sample.player, b.position)
                distance = hypot(*ray)
                if distance < 220 or _dot(ray, b.forward) < .935 * distance:
                    continue
                origin = _source(b, frame, warnings)
                if not origin:
                    continue
                key, w = origin
                track = _Track(key, w.color, w.start, now, [(now, b.position)], w.responded_at is not None)
                self.tracks[b.name] = track
                # For a distant launch reserve one poll to verify that the
                # object moves. A repositioned mine must never fire a tap.
                if distance < 770 or track.answered:
                    continue
                hint = Threat(w.color, w.start, None)
            else:
                shooter = living.get(track.key)
                if (not shooter or shooter.warning not in ("none", track.color) or not before
                        or now - track.born > 1050 or dt < 6 or length < 3
                        or not 420 <= length * 1000 / dt <= 12000
                        or _dot(step, b.forward) < .88 * length or _dot(step, before.forward) < .85 * length):
                    continue
                points = track.points
                points.append((now, b.position))
                while len(points) > 2 and now - points[1][0] >= 75:
                    points.pop(0)
                start, p = points[0]
                v = tuple(x * 1000 / (now - start) for x in _delta(b.position, p))
                eta = _arrival(b, sample, prev, dt, v)
                self.tracks[b.name] = track
                if eta is None:
                    continue
                if shooter.pose:
                    self._recent[track.key] = now, shooter.pose.montage, track.born - track.start
                if track.answered:
                    continue
                hint = Threat(track.color, track.start, eta, hypot(*v))
            current = threats.get(track.key)
            if (not current or current.eta_ms is None
                    or hint.eta_ms is not None and hint.eta_ms < current.eta_ms):
                threats[track.key] = hint
        return threats
