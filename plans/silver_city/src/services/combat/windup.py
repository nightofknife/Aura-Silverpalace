"""Motion evidence for a single observed attack. Times use the game clock, distances use cm."""
from collections import deque
from dataclasses import dataclass
from math import dist, hypot, isfinite


@dataclass(frozen=True, slots=True)
class Sample:
    time: float
    player: tuple[float, float]
    enemy: tuple[float, float]
    distance: float
    height: float


def _point(p):
    return p is not None and len(p) == 2 and all(isfinite(v) for v in p)


def crosses_player(previous, current, player, dt):
    """An untelegraphed, very fast lateral crossing of the player's immediate space."""
    if (not 0 < dt <= 115 or not _point(previous.position) or not _point(current.position)
            or previous.distance_cm is None or current.distance_cm is None
            or not 0 < previous.distance_cm <= 250 or not 0 < current.distance_cm <= 250
            or any(h is None or not abs(h) <= 220 for h in (previous.height_cm, current.height_cm))):
        return False
    x, y = previous.position
    dx, dy = current.position[0] - x, current.position[1] - y
    length = hypot(dx, dy)
    if length < max(145, 1.8 * dt):
        return False
    x, y = x - player[0], y - player[1]
    u = min(1., max(0., -(x * dx + y * dy) / (length * length)))
    return hypot(x + u * dx, y + u * dy) <= 180


class Windup:
    """Track one continuous warning. Losing coordinates invalidates motion evidence."""

    def __init__(self):
        self.first = None
        self.valid = True
        self.recent = deque(maxlen=128)
        self.closest = float("inf")
        self.farthest = 0.
        self.peak_height = self.start_travel = 0.
        self.parry_at = self.response = self.last_hp = None
        self.first_pose = self.counter_at = None

    def observe(self, frame, enemy, previous):
        if not self.valid:
            return
        height = enemy.height_cm
        if (height is None or not isfinite(height) or not _point(frame.position)
                or not _point(enemy.position)):
            self.valid = False
            self.recent.clear()
            return
        p = Sample(frame.time_ms, frame.position, enemy.position, enemy.distance_cm, height)
        if (self.parry_at is not None and previous is not None and self.counter_at is None
                and 0 < p.time - self.parry_at <= 450 and len(frame.enemies) == 1
                and frame.defense_cue == "counter" and previous.defense_cue != "counter"
                and frame.health == previous.health and frame.hits == previous.hits):
            self.counter_at = p.time
            if self.response is None:
                self.response = p
        # Evidence of a first parry interaction. A tap receipt or a skill
        # transition alone does not tell us that the enemy actually struck.
        if (self.parry_at is not None and self.response is None and previous is not None
                and 0 < p.time - self.parry_at <= 400 and frame.hits == previous.hits
                and frame.skill is not None and frame.skill > 0 and frame.skill != previous.skill
                and frame.stamina is not None and previous.stamina is not None
                and frame.stamina - previous.stamina >= 3.8
                and self.last_hp is not None and enemy.health is not None and enemy.health < self.last_hp - 1e-6):
            self.response = p
        self.last_hp = enemy.health
        if self.first is None:
            self.first = p
            self.first_pose = enemy.pose
        self.closest = min(self.closest, p.distance)
        self.farthest = max(self.farthest, p.distance)
        self.peak_height = max(self.peak_height, abs(height))
        if p.time - self.first.time <= 440:
            self.start_travel = max(self.start_travel, dist(self.first.enemy, p.enemy))
        while self.recent and p.time - self.recent[0].time > 500:
            self.recent.popleft()
        self.recent.append(p)

    def _speeds(self, p):
        # Project the enemy's own displacement onto the earlier line of sight.
        # A player sprinting toward a stationary attacker cannot trigger a rush.
        prev = next((q for q in self.recent if 30 <= p.time - q.time <= 75), None)
        if prev is None:
            return 0., 0.
        rate = 1000 / (p.time - prev.time)
        x, y = prev.enemy
        dx, dy = x - p.enemy[0], y - p.enemy[1]
        projection = (x - prev.player[0]) * dx + (y - prev.player[1]) * dy
        return (prev.distance - p.distance) * rate, projection * rate / max(1., prev.distance)

    def _settled(self, p, tolerance=12):
        start = next(q for q in self.recent if p.time - q.time <= 205)
        return (p.time - start.time >= 145
                and all(dist(q.enemy, start.enemy) <= tolerance for q in self.recent if q.time >= start.time))

    def _accelerating(self, p):
        # A dash can take the attacker from over 9 m to contact in two
        # samples. Look for accelerating movement along the original axis.
        first = self.first
        if (first.distance < 310 or abs(p.height) > 160
                or dist(p.player, first.player) > 92):
            return False
        prev = next((q for q in self.recent if 32 <= p.time - q.time <= 80), None)
        if prev is None or prev.time <= first.time:
            return False
        x, y = first.enemy
        rx, ry = x - first.player[0], y - first.player[1]
        dx, dy = x - p.enemy[0], y - p.enemy[1]
        progress = (rx * dx + ry * dy) / first.distance
        lateral = abs(rx * dy - ry * dx) / first.distance
        seconds = (p.time - prev.time) / 1000
        # Require a real first step as well as acceleration. A single
        # position correction after standing still is not a windup.
        initial = dist(prev.enemy, first.enemy)
        slow = initial * 1000 / (prev.time - first.time)
        return (initial >= 1 and 4 <= progress <= 150 and lateral <= max(1., progress * .12)
                and (prev.distance - p.distance) / seconds >= 150
                and dist(p.enemy, prev.enemy) / seconds >= max(80, slow * 1.6))

    def _second_swing(self, p):
        """Motion after a parry can identify a second swing before the light goes out."""
        r = self.response
        if r is None or not 175 <= p.time - r.time <= 500:
            return False
        pause = [q for q in self.recent if 0 <= q.time - r.time <= 145]
        swing = [q for q in self.recent if 0 < p.time - q.time <= 125 and q.time >= r.time]
        return (len(pause) >= 2 and all(dist(q.enemy, r.enemy) <= 35 for q in pause)
                and len(swing) >= 2 and dist(p.enemy, swing[0].enemy) >= 55)

    def can_follow(self):
        """Only a verified first exchange can outlive a short melee light."""
        if not self.valid or not self.recent or self.response is None:
            return False
        return (700 <= self.recent[-1].time - self.first.time <= 1130
                and self.first.distance <= 340 and self.peak_height <= 160)

    def resumed_swing(self):
        """Look for a real pause and renewed displacement after the counter."""
        if not self.valid or not self.recent or self.response is None:
            return False
        p = self.recent[-1]
        if (not 215 <= p.time - self.response.time <= 525 or p.time - self.parry_at < 560
                or p.time - self.first.time > 1320 or p.distance > 425):
            return False
        swing = [q for q in self.recent if 0 < p.time - q.time <= 160]
        if len(swing) < 2:
            return False
        last = swing[0]
        travel = dist(p.enemy, last.enemy)
        # A second impact can move both parties apart. Do not treat an
        # ordinary player step toward a stationary target as an incoming hit.
        if travel < 55 and (travel < 10 or p.distance - last.distance < 55):
            return False
        resting = [q for q in self.recent if self.response.time <= q.time <= p.time - 80]
        for i, start in enumerate(resting):
            pause = [q for q in resting[i:] if q.time - start.time <= 130]
            if (len(pause) >= 3 and pause[-1].time - start.time >= 75
                    and all(dist(q.enemy, start.enemy) <= 12 for q in pause)):
                return True
        return False

    def potential_area(self, contact):
        """Only long, near, ground-level red casts after an actual separation."""
        if not self.valid or not self.recent:
            return False
        p, start = self.recent[-1], self.first
        spread = dist(start.enemy, p.enemy)
        return (1150 <= p.time - start.time <= 1650 and self.closest <= contact
                and self.farthest >= 300 and self.peak_height <= 150
                and (95 <= spread <= 230 or p.distance <= contact and 65 <= spread < 95))

    def trigger(self, warning, contact, lunge):
        """Supplement the established contact and retreat windows after they have had priority."""
        if not self.valid or not self.recent:
            return None
        p, first = self.recent[-1], self.first
        age = p.time - first.time
        d = p.distance
        yellow = warning.color == "yellow"
        if warning.responses:
            # Do not repeat on a long light alone. Require a change in range or motion.
            if (yellow and warning.responses == 1 and 800 <= age <= 1210 and d <= lunge
                    and p.time - warning.responded_at >= 575 and self._second_swing(p)):
                return "second_swing"
            if (warning.responses != 1 or p.time - warning.responded_at < 660
                    or not 1080 <= age <= 1330 or self.closest > contact):
                return None
            travel = dist(self.recent[0].enemy, p.enemy)
            # After a confirmed contact the same swing may push both
            # characters apart by about a capsule radius before returning.
            reach = contact + 40 if self.response is not None else contact
            if (yellow and d <= reach and travel >= 25
                    or not yellow and lunge < d <= 620 and travel <= 100):
                return "chain"
            return None
        if yellow and 135 <= age <= 245 and d >= max(260, .65 * first.distance) and self._accelerating(p):
            return "accelerating"
        closing, inbound = self._speeds(p)
        if (not yellow and first.distance <= contact and 405 <= age <= 555
                and lunge < d <= 500 and dist(p.player, first.player) >= 175
                and inbound >= 100 and closing >= 150):
            return "returning"
        if (yellow and age >= 65 and lunge < d <= 500 and abs(p.height) < 220
                and closing >= 1000 and inbound >= max(730, .5 * closing)
                and d - .18 * closing <= 255):
            return "rush"
        if (yellow and not warning.stationary_windup and 375 <= age <= 530
                and self.closest > contact and d <= 350 and self._settled(p, 20)):
            return "settle"
        if (not yellow and first.height >= 350 and p.height >= 300 and age >= 360
                and p.height <= first.height - 4 and 450 <= d < first.distance):
            return "high"
        if (yellow and 340 <= age <= 570 and 215 < d <= 650 and first.distance >= 350
                and self.peak_height >= 250 and self.peak_height - first.height >= 120
                and 180 <= p.height <= self.peak_height - 1 and closing > 0):
            return "descent"
        # A quiet windup at range is a proxy. There is no projectile timestamp
        # in this sample. Limit both the observation horizon and added lead.
        # Blend the measured contact rate with the net distance closed. A
        # single burst of player motion should not erase the whole windup.
        approach = min(1., max(0., first.distance - d) / 140)
        if yellow:
            lead = approach * min(160., max(0., closing) * .22)
        else:
            lead = approach * min(105., max(0., closing) * .17)
        if (350 <= first.distance <= 1500 and 350 <= d <= 1500
                and self.peak_height < 220 and inbound < 450
                and max(340, 490 + min(90, max(0, d - 500) * .14) - lead) <= age <= 700):
            if self.start_travel <= max(55 + 10 * approach, .065 * first.distance):
                return "far"
            # Some shooters take a short sidestep, then plant their feet.
            # Require a sustained displacement, not a jump out and back.
            if (yellow and d <= 900 and self.closest > contact and self.start_travel <= 115
                    and 55 <= dist(first.enemy, p.enemy) <= 115 and self._settled(p)):
                return "planted"
        return None
