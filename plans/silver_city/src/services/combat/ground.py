"""Conservative checks for a lingering area after the colour has disappeared."""
from collections import deque
from dataclasses import dataclass
from math import dist, hypot

from .timeline import attack_motion


@dataclass
class _Placement:
    born: float
    origin: tuple
    forward: tuple
    red: bool
    cleared: bool = False


class GroundWatch:
    """Local to one live opponent. Neither a stationary object nor a light alone is a hit."""

    def __init__(self):
        self.placements = {}
        self.history = deque(maxlen=16)
        self.red = None

    def clear(self):
        self.placements.clear()
        self.history.clear()
        self.red = None

    def step(self, frame, last, clearing):
        sample = frame.flight
        if (last is None or frame.hits is None or frame.health is None or sample is None or last.flight is None
                or len(frame.enemies) != 1 or len(last.enemies) != 1):
            self.clear()
            return None
        enemy, old = frame.enemies[0], last.enemies[0]
        if ((enemy.uid, enemy.instance) != (old.uid, old.instance) or not enemy.position
                or not enemy.health or enemy.distance_cm is None or frame.hits != last.hits
                or frame.health != last.health):
            self.clear()
            return None
        now, player, radius = frame.time_ms, sample.player, sample.radius
        self.history.append((now, player))
        while now - self.history[0][0] > 185:
            self.history.popleft()
        earlier, previous = self.history[0]
        if enemy.warning == "red":
            if old.warning != "red":
                self.red = (enemy.position, enemy.distance_cm, now)
            elif self.red:
                self.red = (*self.red[:2], now)
        elif self.red and (enemy.warning != "none" or now - self.red[2] > 900):
            self.red = None

        bodies = {b.name: b for b in sample.bodies}
        for name, zone in list(self.placements.items()):
            if (now - zone.born > 5000 or name not in bodies
                    or dist(zone.origin, bodies[name].position) > .25 * radius):
                del self.placements[name]
        seen = {b.name: b.position for b in last.flight.bodies}
        for b in sample.bodies:
            p = b.position
            if (abs(player[2] - sample.half_height - p[2]) > .8 * radius
                    or b.name in seen and dist(p, seen[b.name]) < 4 * radius
                    or b.name not in seen and dist(p, player) > 1400):
                continue
            red = enemy.warning == "red" and dist(p[:2], enemy.position) <= 4.5 * radius
            self.placements[b.name] = _Placement(now, p, b.forward, red)
        for zone in self.placements.values():
            zone.cleared |= dist(player[:2], zone.origin[:2]) >= 11 * radius
        if (enemy.warning != "none" or not enemy.pose or frame.blocked or frame.can_move is not True
                or frame.can_dodge is not True or frame.defense_cue or now - earlier < 70):
            return None
        # A successful dodge may finish before a stationary cast does.
        if self.red and last.defense_cue == "perfect_dodge":
            origin, distance, end = self.red
            if (now - end >= 180 and distance <= 5.5 * radius and enemy.distance_cm >= 9 * radius
                    and dist(origin, enemy.position) <= radius and enemy.pose.montage):
                self.red = None
                return "stationary_cast"

        dx, dy = player[0] - previous[0], player[1] - previous[1]
        dt = now - earlier
        for zone in tuple(self.placements.values()):
            age = now - zone.born
            if age < 200:
                continue
            x, y = player[0] - zone.origin[0], player[1] - zone.origin[1]
            gap = hypot(x, y)
            if zone.red:
                # After backing off, do not linger back inside the same placement.
                if zone.cleared and gap <= 4 * radius and enemy.distance_cm >= 11 * radius:
                    self.placements.clear()
                    return "area_return"
                # A lateral escape can be pinned along the axis of a placed effect.
                fx, fy = zone.forward[:2]
                if (clearing and x * fx + y * fy >= 11 * radius and abs(fx * y - fy * x) <= 3 * radius
                        and dx * fx + dy * fy >= .65 * radius and abs(fx * dy - fy * dx) <= .25 * radius):
                    self.placements.clear()
                    return "area_axis"
            if (440 <= age <= 1750 and gap <= 6 * radius and attack_motion(enemy.pose)
                    and hypot(dx, dy) < .48 * dt
                    and hypot(x + dx * 240 / dt, y + dy * 240 / dt) <= 6 * radius
                    and sum(abs(z.born - zone.born) <= 600 for z in self.placements.values()) >= 3):
                self.placements.clear()
                return "area_cluster"
        return None
