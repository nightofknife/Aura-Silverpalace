"""Keep a lateral approach while one ranged attacker winds up and fires."""
from dataclasses import dataclass
from math import dist

from .body import number


@dataclass(frozen=True, slots=True)
class _Source:
    key: str
    xy: tuple
    clip: str | None
    elapsed: float | None
    length: float | None
    aimed: bool = False


def _movement(clip):
    _, attacking, move = ("_" + clip.casefold()).rpartition("_a_")
    return move.split("_") if attacking else ()


def _phase(source):
    if not source.clip:
        return None
    move = _movement(source.clip)
    if not any("shoot" in t or "barrage" in t or "volley" in t for t in move):
        return "other"
    if any("cooldown" in t or t.endswith("end") for t in move):
        return "other"
    if not (number(source.elapsed) and number(source.length)
            and 0 <= source.elapsed <= source.length and 250 <= source.length <= 8000):
        return "other"
    if any("loop" in t for t in move):
        return "loop"
    if any("enter" in t or "aim" in t or t.endswith("start") for t in move):
        return "windup"
    return "single"


def _source(frame, tracking):
    if frame.enemies:
        enemy, = frame.enemies
        pose = enemy.pose
        if not enemy.position or not enemy.health or not pose:
            return None
        x, y = (a-b for a, b in zip(frame.position, enemy.position))
        horizontal = dist(frame.position, enemy.position)
        facing = x*pose.forward[0] + y*pose.forward[1] >= .55*horizontal
        raised = False
        if pose.left and pose.right and facing:
            # Without a reliable vertical reference an asymmetric raised
            # hand still corroborates a firing animation facing the player.
            if frame.flight and enemy.height_cm is not None:
                z = frame.flight.player[2] + enemy.height_cm
                raised = max(pose.left[2], pose.right[2]) >= z + 10
            else:
                raised = abs(pose.left[2] - pose.right[2]) >= 10
        evidence = enemy.warning == "red" or pose.hint_mask in (2, 3) or raised
        rate = pose.rate or 1.
        return _Source(str(enemy.instance), tuple(enemy.position), pose.montage,
                       pose.position_ms / rate if pose.position_ms is not None else None,
                       pose.length_ms / rate if pose.length_ms is not None else None,
                       evidence)
    # A shooter can leave the lock-on radius while the same animation
    # continues on its world actor. Other actors can be shooting concurrently.
    candidates = []
    for actor in frame.secondary:
        if not actor.position or dist(actor.position, frame.position) < 2450:
            continue
        s = _Source(actor.instance, tuple(actor.position), actor.motion, actor.elapsed_ms, actor.length_ms)
        if s.key == tracking:
            return s
        phase = _phase(s)
        if phase == "loop" or phase == "windup" and any("enter" in t for t in _movement(s.clip)):
            candidates.append(s)
    if len(candidates) == 1 and not tracking:
        return candidates[0]


class BarrageWatch:
    """Watch firing cycles on the animation clock and react to an early impact."""

    def __init__(self):
        self.reset()

    def reset(self):
        self._source = None
        self._phase = None
        self._answered = False
        self._last_dodge = float("-inf")
        self._until = 0.

    def step(self, frame, previous) -> tuple[tuple[float, float], bool] | None:
        now = frame.time_ms
        if (not frame.level.startswith("Dun_") or not frame.position or len(frame.enemies) > 1
                or previous is None or (frame.level, frame.pawn) != (previous.level, previous.pawn)
                or not 0 < now - previous.time_ms <= 150):
            self.reset()
            return None
        old = self._source
        source = _source(frame, old.key if old else None)
        if not source or not 25 <= (distance := dist(frame.position, source.xy)) <= 6000:
            self.reset()
            return None
        if old and (old.key != source.key or dist(source.xy, old.xy) > 600):
            self.reset()
            return None
        phase = _phase(source)
        if phase == "other" or (phase is None and (not old or now > self._until)):
            self.reset()
            return None
        hit = (frame.hits is not None and previous.hits is not None and frame.hits > previous.hits
               and frame.health is not None and previous.health is not None and frame.health < previous.health)
        early_hit = False
        if phase is None:
            # Aimed fire can have a blank interval between raising a weapon
            # and firing. Keep following only the same, still-visible actor.
            due = self._phase == "windup" and self._until - now <= (640 if distance > 1400 else 425)
        else:
            if not old and frame.enemies and not (source.aimed or hit):
                return None
            restart = (old and old.clip == source.clip and old.elapsed is not None
                       and old.elapsed - source.elapsed >= .35*source.length)
            if not old or phase != self._phase or restart:
                self._answered = False
            self._phase = phase
            self._until = now + (1800 if phase == "windup" else 220)
            progress = source.elapsed / source.length
            if phase == "loop":
                # Close fire can hit in the last third of the cycle. At range
                # the next burst is most dangerous right at the phase wrap.
                threshold = .70 if distance > 1400 else .43
                early_hit = hit and progress < .20
                due = threshold <= progress <= .88 or hit and now - self._last_dodge >= 900
            elif phase == "single":
                due = .435 <= progress <= .50
            else:
                due = False
        self._source = source
        dodge = (due and not self._answered and now - self._last_dodge >= 520
                 and frame.can_dodge is True and not frame.blocked and not frame.defense_cue)
        if dodge:
            # An impact at the very start of a new cycle can still be
            # followed by a separately telegraphed release later in it.
            self._answered = not early_hit
            self._last_dodge = now
        return source.xy, dodge
