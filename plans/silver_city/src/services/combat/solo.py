"""One active character. Pick one action for the latest combat frame."""
from dataclasses import dataclass
from math import floor

from .defense import CONTACT_CM, DefenseOptions, DefensePolicy, Enemy, Frame, Reaction


CAST_INTERVAL_MS = 5000


@dataclass(frozen=True)
class SoloOptions:
    auto_parry: bool = True
    auto_dodge: bool = True
    auto_skill: bool = True
    auto_ultimate: bool = True
    reach_cm: int = 200

    def __post_init__(self):
        if any(type(v) is not bool for v in
               (self.auto_parry, self.auto_dodge, self.auto_skill, self.auto_ultimate)):
            raise ValueError("Combat switches must be booleans.")
        if type(self.reach_cm) is not int or not 100 <= self.reach_cm <= 1500:
            raise ValueError("Expected an attack range of 100–1500 cm.")


@dataclass(frozen=True)
class Action:
    action: str
    enemy: Enemy
    direction: int | None = None  # Clockwise steps of 45 degrees from camera forward.


class SoloPolicy:
    def __init__(self, options: SoloOptions):
        self.options = options
        self.defense = DefensePolicy(DefenseOptions(options.auto_parry, options.auto_dodge, False))
        self.stop_reason = None
        self._pawn = None
        self._next_attack = 0
        self._next_cast_ms = 0
        self._ultimate_sent = False
        self.reset()

    def reset(self):
        self.defense.reset()
        self._last_time = None
        self._last_hits = None
        self._focus = None
        self._progress = None
        self._direction = None
        self._defending_until = 0

    @property
    def approaching(self):
        return self._direction is not None

    @staticmethod
    def _heading(bearing, previous):
        # Hysteresis at the eight sector boundaries keeps W down when the
        # camera oscillates either side of the W / W+D boundary.
        if previous is not None and abs((bearing - 45 * previous + 180) % 360 - 180) <= 29:
            return previous
        return floor((bearing + 22.5) / 45) % 8

    def _select(self, enemies):
        nearby = [e for e in enemies if e.health is not None and e.health > 0
                  and e.distance_cm is not None and e.height_cm is not None and abs(e.height_cm) <= 220]
        if not nearby:
            return None
        nearest = min(nearby, key=lambda e: (e.distance_cm, e.uid))
        current = next((e for e in nearby if (e.uid, e.instance) == self._focus), None)
        # Keep hitting the same enemy until it leaves reach. Do not chase a
        # distant survivor past a new target already in striking distance.
        if current and (current.distance_cm <= self.options.reach_cm or
                        (nearest.distance_cm > self.options.reach_cm and
                         current.distance_cm <= nearest.distance_cm + 100)):
            return current
        return nearest

    def mark_cast(self, at_ms):
        """E and Q share a real-time gap. A delayed receipt can only extend it."""
        self._next_cast_ms = max(self._next_cast_ms, at_ms + CAST_INTERVAL_MS)

    def step(self, frame: Frame, *, at_ms=None) -> Action | Reaction | None:
        previous, self._direction = self._direction, None
        if self.stop_reason:
            return None
        if self._pawn is None:
            self._pawn = frame.pawn
        if frame.pawn != self._pawn:
            self.stop_reason = "character_changed"
            return None
        now = frame.time_ms
        if self._last_time is not None and now < self._last_time:
            return None
        duplicate = self._last_time == now
        if duplicate and previous is None:
            return None
        self._last_time = now
        hit = frame.hits is not None and self._last_hits is not None and frame.hits > self._last_hits
        self._last_hits = frame.hits
        reaction = None if duplicate else self.defense.step(frame)
        if reaction:
            self._defending_until = now + 250
            self._next_attack = max(self._next_attack, self._defending_until)
            self._progress = None
            return reaction
        if not duplicate and frame.can_ultimate is False:
            self._ultimate_sent = False
        cfg = self.options
        # Withhold attacks on warning, but don't freeze 2–5 m short of the
        # enemy. A ready defense always takes precedence over pursuit.
        threats = [e.distance_cm for e in frame.enemies
                   if e.health != 0 and (e.warning == "red" and cfg.auto_dodge or
                       e.warning == "yellow" and (cfg.auto_parry or cfg.auto_dodge))]
        if (frame.blocked or now < self._defending_until
                or any(d is None or d <= CONTACT_CM for d in threats)):
            self._progress = None
            return None
        target = self._select(frame.enemies)
        if target is None:
            self._focus = self._progress = None
            return None
        key = target.uid, target.instance
        if self._focus != key:
            previous = None
            self._progress = None
            self._focus = key
        if target.distance_cm > cfg.reach_cm:
            if frame.can_move is not True or target.bearing_deg is None:
                self._progress = None
                return None
            direction = self._heading(target.bearing_deg, previous)
            if duplicate:
                # A repeated game tick may retain an existing hold but must
                # never extend its watchdog or initiate a new key press.
                if previous == direction:
                    self._direction = direction
                return None
            # A retreat or a knockback can move the enemy farther away than
            # when the pursuit began. Track closing from that new separation
            # without extending the deadline for moving away.
            if self._progress is None:
                self._progress = now, target.distance_cm
            else:
                since, peak = self._progress
                # A hit that pushes us back is not an obstruction. Allow
                # the character to recover before judging pursuit again.
                if target.distance_cm < peak - 25 or (hit and target.distance_cm > peak + 25):
                    self._progress = now, target.distance_cm
                elif now - since >= 2000:
                    self.stop_reason = "approach_stalled"
                    return None
                else:
                    self._progress = since, max(peak, target.distance_cm)
            self._direction = direction
            return Action("approach", target, direction)
        self._progress = None
        if duplicate or now < self._next_attack or self.defense.ranged_pending or any(d <= 500 for d in threats):
            return None
        # Defense and attack animation timing use game time. Skill spacing
        # uses elapsed wall time when available, including during time dilation.
        elapsed = now if at_ms is None else at_ms
        if elapsed >= self._next_cast_ms:
            if cfg.auto_ultimate and frame.can_ultimate is True and not self._ultimate_sent:
                self._ultimate_sent = True
                self.mark_cast(elapsed)
                self._next_attack = now + 350
                return Action("ultimate", target)
            if cfg.auto_skill and frame.can_skill is True:
                self.mark_cast(elapsed)
                self._next_attack = now + 220
                return Action("skill", target)
        if frame.can_attack is True:
            self._next_attack = now + 185
            return Action("attack", target)
        return None
