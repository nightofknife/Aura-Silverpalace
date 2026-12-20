"""One decision for the current frame, shared by live play and offline replay."""
from collections import deque
from dataclasses import dataclass, field
from math import hypot, isfinite


CONTACT_CM = 215
LUNGE_LIMIT_CM = 310


@dataclass(frozen=True)
class DefenseOptions:
    auto_parry: bool = True
    auto_dodge: bool = True
    auto_interrupt: bool = True
    parry_delay_ms: int = 340
    dodge_delay_ms: int = 405

    def __post_init__(self):
        if any(type(v) is not bool for v in (self.auto_parry, self.auto_dodge, self.auto_interrupt)):
            raise ValueError("Combat switches must be booleans.")
        if any(type(v) is not int or not 0 <= v <= 1500
               for v in (self.parry_delay_ms, self.dodge_delay_ms)):
            raise ValueError("Expected a reaction delay of 0–1500 ms.")


@dataclass(frozen=True)
class Enemy:
    uid: int
    instance: int
    warning: str
    distance_cm: float | None
    health: float | None = None
    bearing_deg: float | None = None
    height_cm: float | None = None
    position: tuple[float, float] | None = None


@dataclass(frozen=True)
class Frame:
    time_ms: float
    level: str
    pawn: int
    enemies: tuple[Enemy, ...]
    can_parry: bool | None
    can_dodge: bool | None
    can_interrupt: bool | None
    blocked: str | None = None
    stamina: float | None = None
    health: int | None = None
    hits: int | None = None
    skill: int | None = None
    can_attack: bool | None = None
    can_skill: bool | None = None
    can_ultimate: bool | None = None
    can_move: bool | None = None
    position: tuple[float, float] | None = None


@dataclass(frozen=True)
class Reaction:
    action: str
    enemy: Enemy
    elapsed_ms: int
    closing_cm_s: int
    trigger: str = "contact"


@dataclass
class _Warning:
    color: str
    start: float | None
    ranges: deque = field(default_factory=deque)
    responses: int = 0
    responded_at: float | None = None
    peak_cm: float = 0
    near_cm: float = float("inf")
    player_start: tuple[float, float] | None = None
    enemy_start: tuple[float, float] | None = None
    stationary_windup: bool = True

    def backing_away(self, position):
        # Project the attacker's world displacement onto the original line
        # of fire. Pursuit can reduce the gap even as the attacker retreats.
        if self.player_start is None or self.enemy_start is None or position is None:
            return False
        x, y = self.enemy_start
        rx, ry = x - self.player_start[0], y - self.player_start[1]
        dx, dy = position[0] - x, position[1] - y
        distance = hypot(rx, ry)
        return distance > 0 and (rx * dx + ry * dy) / distance >= max(30, .5 * hypot(dx, dy))

    def observe(self, now, distance, position):
        # A stationary windup can end in a small step during the strike.
        # A missing position invalidates the evidence for this whole windup.
        if self.stationary_windup:
            limit = 2 if now - self.start <= 280 else 25
            if (self.enemy_start is None or position is None or distance > 550 or
                    hypot(position[0] - self.enemy_start[0], position[1] - self.enemy_start[1]) > limit):
                self.stationary_windup = False
        self.peak_cm = max(self.peak_cm, distance)
        if self.responded_at is not None and now - self.responded_at >= 350:
            self.near_cm = min(self.near_cm, distance)
        return self.closing(now, distance)

    def closing(self, now, distance):
        # Retain one previous position after a slow (but still valid) read.
        while len(self.ranges) > 1 and now - self.ranges[0][0] >= 90:
            self.ranges.popleft()
        self.ranges.append((now, distance))
        t, d = self.ranges[0]
        return (d - distance) * 1000 / max(10, now - t)

    def follow_up(self, now, distance, closing):
        if self.responded_at is None:
            return True
        since = now - self.responded_at
        if since < 610:
            return False
        if self.color == "red":
            return self.peak_cm >= 240 and self.peak_cm - distance >= 25 and closing > 0
        # A short second windup can fit entirely inside melee range and
        # leave just one tick between the end of the backswing and impact.
        if distance <= CONTACT_CM and since >= 700:
            if since >= 800 and distance - self.near_cm >= 50 and closing < -150:
                return True
            if self.peak_cm - self.near_cm >= 40 and self.peak_cm - distance >= 9 and closing > 50:
                return True
        return self.peak_cm >= 205 and self.peak_cm - distance >= 16 and closing > 0

    def window(self, now, enemy, elapsed, closing):
        """Classify an observed threat independently of skill and enemy IDs."""
        distance = enemy.distance_cm
        if self.color == "blue":
            return "contact" if distance <= 350 else None
        if self.responded_at is None:
            if self.stationary_windup and self.peak_cm <= 100 and self.color == "yellow":
                return "point_blank"
            if CONTACT_CM < distance <= 1200 and elapsed <= 520 and self.backing_away(enemy.position):
                return "retreat"
            if self.stationary_windup and distance > CONTACT_CM and 420 <= elapsed <= 540:
                return "stationary"
        if distance > LUNGE_LIMIT_CM or not self.follow_up(now, distance, closing):
            return None
        # A second yellow strike can reach past 2 m. On a confirmed return
        # inside the cap we need the full input lead time.
        if self.responded_at is not None and self.color == "yellow":
            return "follow_up"
        if distance <= CONTACT_CM or distance - .135 * max(0, closing) < 200:
            return "follow_up" if self.responded_at is not None else "contact"
        return None

    def mark_response(self, now):
        if self.responses >= {"red": 3, "yellow": 2}.get(self.color, 0):
            self.start = None
            return
        self.responses += 1
        self.responded_at = now
        self.peak_cm = 0
        self.near_cm = float("inf")
        self.ranges.clear()


class DefensePolicy:
    """Track each attacker separately. Follow-ups require a new movement cycle."""

    def __init__(self, options: DefenseOptions):
        self.options = options
        self.reset()

    def reset(self):
        self._last = None
        self._warnings = {}
        self._last_input = float("-inf")
        self._knockback_at = None
        self.ranged_pending = False

    def _choose(self, color, frame):
        cfg = self.options
        if color == "yellow" and cfg.auto_parry:
            if frame.can_parry is True:
                return "parry", cfg.parry_delay_ms
            if frame.can_parry is None:
                return None
        if color in ("yellow", "red") and cfg.auto_dodge and frame.can_dodge is True:
            return "dodge", cfg.dodge_delay_ms
        if color == "blue" and cfg.auto_interrupt and frame.can_interrupt is True:
            return "interrupt", 0
        return None

    def _knockback(self, frame, last):
        # Some sustained attacks outlive their warning. Require two actual
        # damage events and two abrupt increases in range to the same enemy.
        if (last is None or frame.can_move is not True or frame.blocked
                or not self.options.auto_dodge or any(e.warning != "none" for e in frame.enemies)):
            self._knockback_at = None
            return None
        if (frame.hits is None or last.hits is None or frame.hits <= last.hits
                or frame.health is None or last.health is None or frame.health >= last.health):
            return None
        alive = [e for e in frame.enemies if e.health and e.distance_cm is not None]
        if len(alive) != 1:
            return None
        enemy = alive[0]
        key = enemy.uid, enemy.instance
        prev = next((e for e in last.enemies if (e.uid, e.instance) == key), None)
        if prev is None or prev.distance_cm is None or enemy.distance_cm - prev.distance_cm < 25:
            return None
        previous = self._knockback_at
        self._knockback_at = key, frame.time_ms
        if previous is None or previous[0] != key or frame.can_dodge is not True:
            return None
        gap = frame.time_ms - previous[1]
        if gap > 550 or frame.time_ms - self._last_input < 1000:
            return None
        self._last_input = frame.time_ms
        self._knockback_at = None
        speed = (prev.distance_cm - enemy.distance_cm) * 1000 / max(10, frame.time_ms - last.time_ms)
        return Reaction("dodge", enemy, round(gap), round(speed), "knockback")

    def step(self, frame: Frame) -> Reaction | None:
        if frame.blocked and frame.blocked != "action_locked":
            self.reset()
            return None
        last = self._last
        if last and last.time_ms == frame.time_ms and last.pawn == frame.pawn and last.level == frame.level:
            return None
        # After a cut, an already active warning has an unknown start time.
        continuous = (last is not None and last.level == frame.level and last.pawn == frame.pawn
                      and 0 < frame.time_ms - last.time_ms <= 150)
        self._last = frame
        self.ranged_pending = False
        recovery = self._knockback(frame, last if continuous else None)
        old, self._warnings = self._warnings, {}
        candidates, close_red = [], []
        for enemy in frame.enemies:
            if enemy.health == 0:
                continue
            key = (enemy.uid, enemy.instance)
            w = old.get(key) if continuous else None
            if w is None or w.color != enemy.warning:
                # A visible color change also starts a new attack even if
                # the neutral frame in between was shorter than one poll.
                start = frame.time_ms if w and w.color in ("none", "yellow", "red", "blue") else None
                w = _Warning(enemy.warning, start, player_start=frame.position, enemy_start=enemy.position)
            self._warnings[key] = w
            distance = enemy.distance_cm
            if w.start is None or enemy.warning == "none":
                continue
            if distance is None or not isfinite(distance) or distance < 0:
                w.start = None
                continue
            closing = w.observe(frame.time_ms, distance, enemy.position)
            if frame.blocked:
                # An execution lock denies input, but warning time and
                # separation continue to advance on the same game clock.
                continue
            choice = self._choose(enemy.warning, frame)
            if choice is None:
                continue
            action, delay = choice
            elapsed = round(frame.time_ms - w.start)
            trigger = w.window(frame.time_ms, enemy, elapsed, closing)
            if trigger is None:
                continue
            # Allow one click plus one poll before the earliest observed
            # impacts (~360 ms at contact, ~450 ms for retreating fire).
            if trigger == "point_blank":
                delay = min(delay, 260)
            if trigger == "retreat":
                if action == "dodge":
                    delay = max(0, delay - 65)
                if elapsed + 120 >= delay:
                    self.ranged_pending = True
            if frame.time_ms - self._last_input < 180:
                continue
            if elapsed >= delay:
                candidates.append(Reaction(action, enemy, elapsed, round(closing), trigger))
            elif (enemy.warning == "red" and distance <= CONTACT_CM and delay - elapsed <= 65
                  and trigger == "contact"):
                # One click can consume the gap between the two default
                # timings. Only bring a close red forward if a yellow is due.
                close_red.append(Reaction("dodge", enemy, elapsed, round(closing), "overlap"))
        if not candidates:
            return recovery
        if close_red and any(r.enemy.warning == "yellow" for r in candidates):
            candidates.extend(close_red)
        # One dodge can answer simultaneous red and yellow warnings. Do not
        # replay a lower priority press on the next poll.
        priority = {"red": 0, "yellow": 1, "blue": 2}
        result = min(candidates, key=lambda r: (priority[r.enemy.warning], r.enemy.distance_cm, r.enemy.uid))
        self._last_input = frame.time_ms
        for item in candidates:
            enemy = item.enemy
            self._warnings[enemy.uid, enemy.instance].mark_response(frame.time_ms)
        return result
