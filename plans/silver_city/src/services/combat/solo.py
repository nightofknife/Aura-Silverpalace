"""One active character. Pick one action for the latest combat frame."""
from dataclasses import dataclass
from math import atan2, degrees, dist, floor, isfinite

from .arena import ArenaWatch
from .body import spawning
from .defense import CONTACT_CM, DefenseOptions, DefensePolicy, Enemy, Frame, Reaction
from .timeline import escape_bearing


CAST_INTERVAL_MS = 5000


@dataclass(frozen=True)
class SoloOptions:
    auto_parry: bool = True
    auto_dodge: bool = True
    auto_skill: bool = True
    auto_ultimate: bool = True
    reach_cm: int = 200
    # Keep the field-tested solo preset. Blue interruption is explicitly opt-in.
    auto_interrupt: bool = False
    cast_interval_ms: int = CAST_INTERVAL_MS
    adaptive_defense: bool = True
    parry_feedback: bool = True

    @classmethod
    def basic_ultimate_only(cls):
        """Defense study preset. Keep the game's own Q readiness and animation checks."""
        return cls(auto_skill=False, auto_ultimate=True, auto_interrupt=False, cast_interval_ms=0)

    def __post_init__(self):
        if any(type(v) is not bool for v in
               (self.auto_parry, self.auto_dodge, self.auto_skill, self.auto_ultimate, self.auto_interrupt,
                self.adaptive_defense, self.parry_feedback)):
            raise ValueError("Combat switches must be booleans.")
        if type(self.reach_cm) is not int or not 100 <= self.reach_cm <= 1500:
            raise ValueError("Expected an attack range of 100–1500 cm.")
        if type(self.cast_interval_ms) is not int or not 0 <= self.cast_interval_ms <= 60_000:
            raise ValueError("Invalid cast interval.")


@dataclass(frozen=True)
class Action:
    action: str
    enemy: Enemy | None
    direction: int | None = None  # Clockwise steps of 45 degrees from camera forward.
    movement_reason: str | None = None


class SoloPolicy:
    def __init__(self, options: SoloOptions):
        self.options = options
        self.defense = DefensePolicy(DefenseOptions(options.auto_parry, options.auto_dodge, options.auto_interrupt,
                                                    adaptive_defense=options.adaptive_defense,
                                                    parry_feedback=options.parry_feedback))
        self.stop_reason = None
        self._pawn = None
        self._next_attack = 0
        self._next_cast_ms = 0
        self._ultimate_sent = False
        self._intro_until = None
        self._arena = ArenaWatch()
        self.reset()

    def reset(self):
        self.defense.reset()
        self._last_time = None
        self._last_hits = None
        self._focus = None
        self._progress = None
        self._correction = None
        self._direction = None
        self._defending_until = 0
        self._escape_side = None
        self._impact = None
        self._previous = None
        self._last_target = None
        self._rejoin = None
        self._strafe = None

    def _pushed_back(self, frame, target, hit):
        # Hit counts can change before knockback moves the capsule. Measure
        # displacement from the fixed impact point, so enemy retreat or damage
        # against a wall cannot keep extending the pursuit deadline.
        now = frame.time_ms
        key = target.uid, target.instance
        if hit and frame.position and target.position:
            self._impact = now, key, frame.position, target.position
        if self._impact is None:
            return False
        at, source, origin, anchor = self._impact
        if source != key or not frame.position or not 0 <= now - at <= 380:
            self._impact = None
        elif dist(frame.position, anchor) > dist(origin, anchor) + 25:
            self._impact = None
            return True
        return False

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

    @staticmethod
    def _distance(enemy):
        if enemy.pose and enemy.pose.melee_cm is not None:
            return min(enemy.distance_cm, enemy.pose.melee_cm)
        return enemy.distance_cm

    def _opening(self, frame):
        if self._intro_until == 0:
            return False
        if self._intro_until is None:
            self._intro_until = frame.time_ms + 15_000
        if (frame.time_ms < self._intro_until and frame.level.startswith("Dun_")
                and len(frame.enemies) == 1 and not frame.hits
                and frame.enemies[0].health == 1 and frame.enemies[0].warning == "none"
                and spawning(frame.enemies[0])):
            return True
        self._intro_until = 0
        return False

    def _select(self, enemies):
        nearby = [e for e in enemies if e.health is not None and e.health > 0
                  and e.distance_cm is not None and e.height_cm is not None and abs(e.height_cm) <= 220]
        if not nearby:
            return None
        nearest = min(nearby, key=lambda e: (self._distance(e), e.uid))
        current = next((e for e in nearby if (e.uid, e.instance) == self._focus), None)
        # Keep hitting the same enemy until it leaves reach. Do not chase a
        # distant survivor past a new target already in striking distance.
        if current and (self._distance(current) <= self.options.reach_cm or
                        (self._distance(nearest) > self.options.reach_cm and
                         self._distance(current) <= self._distance(nearest) + 100)):
            return current
        return nearest

    def _correct_heading(self, frame, target, direction):
        """Try the adjacent sector once when a nearly aligned approach stops closing."""
        since, _ = self._progress
        if self._correction is None or self._correction[0] != since:
            self._correction = (since, frame.position, False)
        _, start, tried = self._correction
        if (tried or start is None or frame.position is None or frame.time_ms - since < 750
                or frame.skill not in (None, -1, 0) or any(e.warning != "none" for e in frame.enemies)):
            return direction
        dx, dy = frame.position[0] - start[0], frame.position[1] - start[1]
        error = (target.bearing_deg - 45*direction + 180) % 360 - 180
        # Both headings are within the original hysteresis band. A slow slide along
        # an obstacle can otherwise hold the old one until the 2 s stall deadline.
        if dx*dx + dy*dy <= 100**2 and 16 <= abs(error) <= 29:
            self._correction = (since, start, True)
            return (direction + (1 if error > 0 else -1)) % 8
        return direction

    def _pursuing(self, frame, target, since):
        # A fast moving objective can be pulling away even while we cover
        # actual ground. Keep the two second timeout for a stationary hero.
        if (not frame.level.startswith("Dun_") or not target.pose or not target.pose.velocity
                or not self._correction or self._correction[0] != since
                or not self._correction[1] or not frame.position or frame.time_ms - since >= 7000):
            return False
        vx, vy = target.pose.velocity
        return vx*vx + vy*vy > 350**2 and dist(self._correction[1], frame.position) >= 350

    def _reacquire(self, frame):
        """Pursue only a previously seen actor with a fresh, unambiguous identity."""
        if frame.enemies:
            self._rejoin = None
            self._last_target = None
            if len(frame.enemies) == 1 and frame.enemies[0].health:
                e = frame.enemies[0]
                self._last_target = e.uid, e.instance
            return None
        key = frame.distant_target
        if (not key or key != self._last_target or not frame.position
                or not frame.level.startswith("Dun_")):
            return None
        matches = [a for a in frame.secondary if a.instance == str(key[1])]
        if len(matches) != 1:
            return None
        pos = matches[0].position
        distance = dist(pos, frame.position)
        if not 2470 <= distance <= 6000:
            return None
        now = frame.time_ms
        if not self._rejoin:
            self._rejoin = now, now, distance
        start, progress, best = self._rejoin
        if now - start >= 8500 or now - progress >= 2100:
            return None
        if distance + 55 < best:
            self._rejoin = start, now, distance
        return pos

    def _relocate(self, frame, target, goal, reason, previous):
        if (not frame.position or frame.can_move is not True or frame.control_yaw_deg is None
                or not isfinite(frame.control_yaw_deg) or not all(isfinite(v) for v in goal)):
            return None
        dx, dy = (q-p for p, q in zip(frame.position, goal))
        if dx*dx + dy*dy < 35**2:
            return None
        bearing = degrees(atan2(dy, dx)) - frame.control_yaw_deg
        if reason == "flank":
            # Remain on one side of the line of fire. At range, keep a
            # forward component so we get back into attack range.
            if self._strafe is None:
                self._strafe = -1 if (bearing % 360) < 180 else 1
            offset = 43 if dx*dx+dy*dy > 350**2 else 73
            if self._arena.outer_lava:
                # Cross the firing line on the side that leads inward.
                x, y = frame.position
                if x*x + y*y >= 1150**2:
                    self._strafe = 1 if x*dy - y*dx > 0 else -1
                    offset = 87
            bearing += self._strafe * offset
        self._direction = self._heading(bearing, previous)
        self._progress = self._correction = None
        return Action("approach", target, self._direction, reason)

    def mark_cast(self, at_ms):
        """E and Q share a real-time gap. A delayed receipt can only extend it."""
        self._next_cast_ms = max(self._next_cast_ms, at_ms + self.options.cast_interval_ms)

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
        if not duplicate:
            self._safe_goal = (self._arena.step(frame, self._previous)
                               if self.options.adaptive_defense and self.options.auto_dodge else None)
            self._far_goal = self._reacquire(frame)
            self._previous = frame
        if self._opening(frame):
            return None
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
                       e.warning == "yellow" and (cfg.auto_parry or cfg.auto_dodge) or
                       e.warning == "blue" and cfg.auto_interrupt)]
        evade = self.defense.waiting_for_area
        if not evade:
            self._escape_side = None
        if (frame.blocked or now < self._defending_until or self.defense.waiting_for_follow_up
                or not evade and any(d is None or d <= CONTACT_CM for d in threats)):
            self._progress = None
            return None
        target = self._select(frame.enemies)
        shooter = self.defense.shooter
        if not shooter:
            self._strafe = None
        if frame.level.startswith("Dun_"):
            goal, reason = self._safe_goal, "return_to_safety"
            if not goal and shooter and (not target or self._distance(target) > cfg.reach_cm):
                goal, reason = shooter, "flank"
            if not goal and not target and not self._arena.outer_lava:
                goal, reason = self._far_goal, "reacquire"
            if goal:
                if duplicate:
                    self._direction = previous
                    return None
                move = self._relocate(frame, target, goal, reason, previous)
                if move:
                    return move
        if target is None:
            self._focus = self._progress = None
            return None
        key = target.uid, target.instance
        if self._focus != key:
            self._escape_side = None
            self._impact = None
            previous = None
            self._progress = None
            self._focus = key
        if self._distance(target) > cfg.reach_cm or evade:
            if frame.can_move is not True or target.bearing_deg is None:
                self._progress = None
                return None
            bearing = target.bearing_deg
            if evade:
                # Leave the old ground position, arc around the attacker and
                # rejoin pursuit when it moves, starts a new attack or times out.
                hazard = self.defense.crossfire.escape
                if hazard and frame.position and target.position:
                    origin, ranged = hazard
                    x, y = frame.position
                    # Use the secondary emitter as the origin, while keeping
                    # the selected opponent and the same movement lease.
                    yaw = atan2(target.position[1]-y, target.position[0]-x)
                    offset = degrees(atan2(origin[1]-y, origin[0]-x) - yaw)
                    self._escape_side = self._escape_side or (1 if (offset % 360) > 180 else -1)
                    bearing += offset + self._escape_side * (90 if ranged else 130)
                else:
                    bearing, self._escape_side = escape_bearing(target, frame.position, self._escape_side)
            direction = self._heading(bearing, previous)
            if duplicate:
                # A repeated game tick may retain an existing hold but must
                # never extend its watchdog or initiate a new key press.
                if previous == direction:
                    self._direction = direction
                return None
            if evade:
                self._progress = self._correction = None
                self._direction = direction
                return Action("approach", target, direction)
            # A retreat or a knockback can move the enemy farther away than
            # when the pursuit began. Track closing from that new separation
            # without extending the deadline for moving away.
            if self._pushed_back(frame, target, hit) or self._progress is None:
                self._progress = now, target.distance_cm
            else:
                since, peak = self._progress
                # A hit that pushes us back is not an obstruction. Allow
                # the character to recover before judging pursuit again.
                if target.distance_cm < peak - 25 or (hit and target.distance_cm > peak + 25):
                    self._progress = now, target.distance_cm
                elif now - since >= 2000 and not self._pursuing(frame, target, since):
                    self.stop_reason = "approach_stalled"
                    return None
                else:
                    self._progress = since, max(peak, target.distance_cm)
            direction = self._correct_heading(frame, target, direction)
            self._direction = direction
            return Action("approach", target, direction)
        self._progress = None
        if duplicate or now < self._next_attack or self.defense.ranged_pending or any(d <= 500 for d in threats):
            return None
        # Defense and attack animation timing use game time. Skill spacing
        # uses elapsed wall time when available, including during time dilation.
        elapsed = now if at_ms is None else at_ms
        if elapsed >= self._next_cast_ms:
            # The airborne transition exposes a melee target before it can
            # take damage. Keep Q for the first confirmed vulnerable phase.
            transforming = (frame.level == "Dun_AirshipBattle_P" and target.health == 1 and target.pose
                            and target.pose.montage == "AN_MementoMori_Air_C_H_ChangeState_ToDeath_Montage")
            if cfg.auto_ultimate and frame.can_ultimate is True and not self._ultimate_sent and not transforming:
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
