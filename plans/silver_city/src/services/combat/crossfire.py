"""Separate animated threats from targetable enemies in instance encounters."""
from dataclasses import dataclass
from math import dist

from .body import actor_sample, number, vector


@dataclass(frozen=True, slots=True)
class Secondary:
    instance: str
    position: tuple[float, float]
    motion: str | None
    elapsed_ms: float | None
    length_ms: float | None


def secondary_actors(raw, enemies, center):
    if not isinstance(raw, dict) or raw.get("available") is not True or not vector(center):
        return ()
    rows = raw.get("actors")
    if (not isinstance(rows, list) or not 2 <= len(rows) <= 13
            or not all(isinstance(row, dict) for row in rows) or not actor_sample(raw, rows)):
        return ()
    ids = [a.get("actor_id") for a in rows]
    if ids.count("self") != 1:
        return ()
    hero = rows[ids.index("self")].get("position_cm")
    if not vector(hero) or dist(hero, center) > 3:
        return ()
    tracked = {str(e.instance) for e in enemies}
    result = []
    for a, key in zip(rows, ids):
        pos = a.get("position_cm")
        if (not isinstance(key, str) or not key.isdecimal() or key in tracked or ids.count(key) != 1
                or not vector(pos) or abs(pos[2]-center[2]) > 350):
            continue
        clip = a.get("montage")
        t, length, rate, scale = (a.get(k) for k in ("position_s", "length_s", "rate", "scale"))
        if (isinstance(clip, str) and 0 < len(clip) <= 96
                and all(number(v) for v in (t, length, rate, scale))
                and 0 <= t <= length <= 120 and 0 < rate <= 10 and 0 < scale <= 10):
            factor = 1000. / (rate*scale)
            motion = Secondary(key, tuple(pos[:2]), clip, t*factor, length*factor)
        else:
            motion = Secondary(key, tuple(pos[:2]), None, None, None)
        result.append(motion)
    return tuple(result)


class Crossfire:
    """Keep clear of a close channel or aimed volley while it remains active."""

    @dataclass
    class _Window:
        kind: str
        starts: float
        ends: float
        position: tuple
        due: float | None = None
        fired: bool = False

    def __init__(self):
        self._tracked = {}
        self.escape = None
        self.imminent = None
        self.sidearm_due = None

    def step(self, frame, last):
        now = frame.time_ms
        old, self._tracked = self._tracked, {}
        self.escape = None
        self.imminent = None
        self.sidearm_due = None
        if (not last or not frame.position or not frame.level.startswith("Dun_")
                or (last.level, last.pawn) != (frame.level, frame.pawn)
                or not 0 < now - last.time_ms <= 150):
            return
        options = []
        for a in frame.secondary:
            key, clip = a.instance, a.motion
            parts = clip.casefold().split("_") if clip else []
            current = old.get(key)
            if current and (now > current.ends or dist(current.position, a.position) > 620):
                current = None
            distance = dist(a.position, frame.position)
            if "a" in parts and a.elapsed_ms is not None and a.length_ms:
                token = next((p for p in reversed(parts) if p not in ("a", "montage")), "")
                start = now - a.elapsed_ms
                weapon = "lshootgun" in parts or "rshootgun" in parts
                flame = "flameaccordion" in parts
                previous = current
                if token.endswith("aimstart"):
                    # The gun's first round arrives about 965 ms after the
                    # visible aim clip ends. Retain that clock across the gap.
                    due = start + a.length_ms + 710 if weapon and 1450 <= a.length_ms <= 1850 else None
                    current = self._Window("aim", start + .84*a.length_ms, start + a.length_ms + 1400,
                                           a.position, due)
                elif token.startswith("shoot"):
                    # Damage starts on the *next* clip's first frame. AimEnd
                    # cancels this prediction if the volley is interrupted.
                    due = start + a.length_ms - 240 if weapon and 850 <= a.length_ms <= 1150 else None
                    current = self._Window("volley", start, start + min(2200, a.length_ms + 250),
                                           a.position, due)
                elif token.endswith("start") and a.length_ms <= 1450:
                    # Crossing the flame zone must start before the loop.
                    current = self._Window("flame_start" if flame else "channel", start,
                                           start + a.length_ms + 350, a.position)
                elif token.endswith("loop") and 750 <= a.length_ms <= 4500:
                    current = self._Window("flame_loop" if flame else "channel", start,
                                           start + min(3200, a.length_ms), a.position)
                    if (not flame and a.elapsed_ms <= 185 and distance <= 405
                            and last.position and dist(last.position, frame.position) < 35):
                        self.imminent = key
                else:
                    current = None
                if (current and previous and current.kind == previous.kind
                        and abs(current.starts - previous.starts) < .35*a.length_ms):
                    current.fired = previous.fired
            elif parts and not ("h" in parts and any("hit" in p for p in parts)):
                current = None
            if not current or now > current.ends:
                continue
            current.position = a.position
            self._tracked[key] = current
            flame = current.kind in ("flame_start", "flame_loop")
            ranged = current.kind in ("aim", "volley")
            reach = 980 if flame else 1450 if ranged else 740
            if now < current.starts or not 25 <= distance <= reach:
                continue
            options.append((ranged, distance, key, a.position))
            if (current.due is not None and not current.fired and distance <= 1050
                    and 0 <= now - current.due <= 140):
                self.sidearm_due = key
                current.fired = True
            if current.kind == "flame_loop" and distance <= 950:
                # The second pulse can still land after the opening dodge.
                age = now - current.starts
                if 0 <= age <= 155 or 1130 <= age <= 1280:
                    self.imminent = key
        if options:
            ranged, _, _, position = min(options)
            self.escape = position, ranged


class ChargeWatch:
    """Retain a witnessed red charge while brief hit reactions obscure it."""

    def __init__(self):
        self.pending = None

    def step(self, frame, previous):
        pending, self.pending = self.pending, None
        if (not previous or not frame.level.startswith("Dun_") or len(frame.enemies) != 1
                or len(previous.enemies) != 1 or not frame.position
                or frame.health != previous.health or frame.hits != previous.hits):
            return False
        e, old = frame.enemies[0], previous.enemies[0]
        p = e.pose
        if (not p or not p.montage or p.hint_mask not in (2, 3) or e.warning != "none"
                or (e.uid, e.instance) != (old.uid, old.instance) or not e.position
                or not e.distance_cm or e.distance_cm > 700 or not e.health):
            return False
        terms = p.montage.casefold().split("_")
        if ("a" in terms and any("charge" in term for term in terms) and any(t.endswith("start") for t in terms)
                and p.length_ms and p.rate and p.position_ms is not None and p.position_ms < 220
                and 850 <= p.length_ms / p.rate <= 2700):
            at = frame.time_ms - p.position_ms / p.rate
            self.pending = at + .54*p.length_ms / p.rate, e.position
            return False
        if pending is None or not ("h" in terms and any("hit" in term for term in terms)):
            return False
        when, position = pending
        if dist(position, e.position) > 175 or frame.time_ms - when > 170:
            return False
        if frame.time_ms < when:
            self.pending = pending
            return False
        x, y = (a-b for a, b in zip(frame.position, e.position))
        fx, fy = p.forward
        return x*fx + y*fy >= .60*e.distance_cm
