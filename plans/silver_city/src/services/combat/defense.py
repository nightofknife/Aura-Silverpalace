"""One decision for the current frame, shared by live play and offline replay."""
from collections import deque
from dataclasses import dataclass, field, replace
from math import dist, hypot, isfinite

from .body import (advancing, descending, incoming_combo, melee_windup, resumed_melee, returning_arm,
                   turning_charge)
from .ground import GroundWatch
from .crossfire import ChargeWatch, Crossfire, Secondary
from .barrage import BarrageWatch
from .landings import LandingTracker
from .moves import MoveWatch, secondary_impact
from .projectiles import FlightSample, ProjectileTracker
from .timeline import (Pose, _inbound, attack_motion, continued_swing, opening_burst, reach_window,
                       rushing, sudden_turn, turning_swing)
from .windup import Windup, crosses_player


CONTACT_CM = 215
LUNGE_LIMIT_CM = 310
MAX_GAP_MS = 150


@dataclass(frozen=True)
class DefenseOptions:
    auto_parry: bool = True
    auto_dodge: bool = True
    auto_interrupt: bool = True
    parry_delay_ms: int = 340
    dodge_delay_ms: int = 405
    adaptive_defense: bool = True
    parry_feedback: bool = True

    def __post_init__(self):
        if any(type(v) is not bool for v in
               (self.auto_parry, self.auto_dodge, self.auto_interrupt, self.adaptive_defense, self.parry_feedback)):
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
    pose: Pose | None = None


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
    defense_cue: str | None = None
    flight: FlightSample | None = None
    secondary: tuple[Secondary, ...] = ()
    flash: str | None = None
    flash_age_ms: int | None = None
    control_yaw_deg: float | None = None
    distant_target: tuple[int, int] | None = None


@dataclass(frozen=True)
class Reaction:
    action: str
    enemy: Enemy | None
    elapsed_ms: int
    closing_cm_s: int
    trigger: str = "contact"
    eta_ms: int | None = None
    source_object: str | None = None
    move_clip: str | None = None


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
    motion: Windup | None = None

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
        self._damage_at = None
        self._swing = None
        self._cover = None
        self._evaded_at = None
        self.ranged_pending = False
        self._area = None
        self._tail = None
        self._sustained = False
        self._shots = ProjectileTracker()
        self._ground = GroundWatch()
        self.crossfire = Crossfire()
        self._charge = ChargeWatch()
        self._landings = LandingTracker()
        self._barrage = BarrageWatch()
        self._moves = MoveWatch()
        self.shooter = None

    @property
    def waiting_for_area(self):
        return self._sustained or self._area is not None or self.crossfire.escape is not None

    @property
    def waiting_for_follow_up(self):
        if self._moves.active:
            return self._moves.halt
        recovering = self._evaded_at is not None and (self._last.defense_cue == "perfect_dodge"
                                                      or self._last.enemies[0].pose.hint_mask == 3)
        if (self._cover or recovering) and not self.waiting_for_area:
            return True
        # A hit-stop can push the counter cue past the normal 250 ms tap
        # guard. A second block can also arrive before the first cue clears.
        if self._swing and self._swing[2] == "parry" and self.options.parry_feedback:
            budget = 420 if self._last.defense_cue == "counter" else 355
            if self._last.enemies[0].pose.hint_mask == 1:
                budget = max(budget, 460)
            if self._last.time_ms - self._swing[1] <= budget:
                return True
        # A basic attack here can turn the current parry into an offensive
        # counter and lock out the next block. Only reserve the short tail.
        if not self._tail or self._last.defense_cue != "counter":
            return False
        _, motion, light = self._tail
        return (motion.valid and motion.counter_at is not None
                and self._last.time_ms - light <= 190
                and self._last.time_ms - motion.counter_at <= 530)

    def _after_warning(self, frame, last):
        # Re-entering an active ground effect immediately after a successful
        # dodge can cause a train of hits. Do not stop tracking fresh attacks.
        if not self.options.adaptive_defense or last is None:
            self._area = self._tail = None
            return
        live = [e for e in frame.enemies if e.health and e.health > 0]
        if (len(live) != 1 or live[0].warning != "none" or not live[0].position
                or live[0].distance_cm is None or not isfinite(live[0].distance_cm)):
            self._area = self._tail = None
            return
        enemy = live[0]
        key = enemy.uid, enemy.instance
        prior = self._warnings.get(key)
        if (self.options.auto_dodge and prior and prior.color == "red" and prior.responded_at is not None
                and prior.motion and prior.motion.potential_area(CONTACT_CM)):
            origin = prior.motion.first
            self._area = key, origin.enemy, prior.motion.recent[-1].enemy, origin.time + 4100
        if self._area:
            source, center, finish, expires = self._area
            moved_clear = dist(center, enemy.position) > 270 and dist(finish, enemy.position) > 115
            if source != key or frame.time_ms >= expires or moved_clear:
                self._area = None
        if (prior and prior.color == "yellow" and prior.responses == 1
                and prior.motion and prior.motion.can_follow()):
            self._tail = key, prior.motion, last.time_ms
        if not self._tail:
            return None
        source, motion, last_light = self._tail
        age = frame.time_ms - last_light
        if (key != source or age > (1000 if motion.counter_at is not None else 190) or frame.hits != last.hits
                or frame.health != last.health or frame.blocked):
            self._tail = None
            return None
        motion.observe(frame, enemy, last)
        choice = self._choose("yellow", frame)
        if not choice or frame.time_ms - self._last_input < 180:
            return None
        if age <= 190 and motion.resumed_swing():
            trigger = "late_swing"
        elif (motion.counter_at is not None and 490 <= frame.time_ms - motion.counter_at <= 1550
              and len(last.enemies) == 1 and last.enemies[0].uid == enemy.uid
              and continued_swing(enemy, last.enemies[0], frame, last, motion.first_pose)):
            trigger = "hand_sweep"
        else:
            return None
        self._tail = None
        self._last_input = frame.time_ms
        return Reaction(choice[0], enemy, round(frame.time_ms - motion.first.time), 0, trigger)

    def warning_history(self):
        """Only useful for a single discarded slow read, never for a hard reset."""
        if self.options.adaptive_defense and self._last is not None:
            active = {key: w for key, w in self._warnings.items()
                      if w.start is not None and w.color in ("yellow", "red")}
            if active:
                return self._last, self._last_input, active

    def resume_warnings(self, snapshot, frame):
        last, last_input, warnings = snapshot
        if (frame.pawn != last.pawn or frame.level != last.level
                or not 0 < frame.time_ms - last.time_ms <= MAX_GAP_MS):
            return
        for enemy in frame.enemies:
            key = enemy.uid, enemy.instance
            w = warnings.get(key)
            if w and w.color == enemy.warning and enemy.health and enemy.health > 0:
                self._warnings[key] = w
        if self._warnings:
            self._last, self._last_input = last, last_input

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

    def _crossing(self, frame, last):
        # With no colour evidence, a parry is unsafe. Require actual enemy
        # displacement and reject an apparent crossing caused by knockback.
        if (not self.options.adaptive_defense or not self.options.auto_dodge
                or frame.blocked or frame.can_dodge is not True or frame.can_move is not True
                or frame.time_ms - self._last_input < 850
                or frame.hits is None or frame.hits != last.hits
                or frame.health is None or frame.health != last.health
                or not frame.position or not last.position or dist(frame.position, last.position) > 100
                or any(e.warning != "none" for e in frame.enemies)):
            return None
        alive = [e for e in frame.enemies if e.health and e.health > 0]
        if len(alive) != 1:
            return None
        enemy = alive[0]
        prev = next((p for p in last.enemies if (p.uid, p.instance) == (enemy.uid, enemy.instance)), None)
        dt = frame.time_ms - last.time_ms
        if (prev is None or prev.warning != "none" or enemy.distance_cm is None or prev.distance_cm is None):
            return None
        if sudden_turn(enemy, prev, frame, last):
            trigger = "turn_strike"
        elif opening_burst(enemy, prev, frame, last):
            trigger = "unlit_burst"
        elif prev.health != enemy.health:
            return None
        elif crosses_player(prev, enemy, last.position, dt):
            trigger = "crossing"
        elif (dt <= 115 and last.can_move is True and enemy.distance_cm >= 500
              and prev.height_cm is not None and enemy.height_cm is not None
              and prev.height_cm < 180 <= enemy.height_cm and enemy.height_cm - prev.height_cm >= 105):
            trigger = "takeoff"
        else:
            return None
        self._last_input = frame.time_ms
        speed = (prev.distance_cm - enemy.distance_cm) * 1000 / dt
        return Reaction("dodge", enemy, round(dt), round(speed), trigger)

    def _track_cover(self, frame, last):
        """Reserve attack and pursuit only after observing the actual defensive animation."""
        if (not self.options.adaptive_defense or not frame.level.startswith("Dun_") or last is None
                or len(frame.enemies) != 1 or len(last.enemies) != 1):
            self._swing = self._cover = self._evaded_at = None
            return
        e, prev = frame.enemies[0], last.enemies[0]
        p, before = e.pose, prev.pose
        # A light can go out on the very frame after the perfect dodge.
        # Keep the brief recovery across combo segments with the same owner.
        if (not self.options.auto_dodge or not attack_motion(p) or not e.health
                or (e.uid, e.instance) != (prev.uid, prev.instance) or e.warning != "none"
                or (before and p.montage == before.montage and before.position_ms is not None
                    and p.position_ms is not None and p.position_ms < before.position_ms)
                or frame.hits != last.hits or frame.health != last.health or frame.blocked):
            self._evaded_at = None
        elif frame.defense_cue == "perfect_dodge" and last.defense_cue != frame.defense_cue:
            self._evaded_at = frame.time_ms
        elif self._evaded_at is not None and frame.time_ms - self._evaded_at > (1150 if p.hint_mask == 3 else 720):
            self._evaded_at = None
        if (not p or not before or not p.montage or p.montage != before.montage
                or (e.uid, e.instance) != (prev.uid, prev.instance) or not e.health
                or e.warning != "none" or prev.warning != "none"
                or p.position_ms is None or before.position_ms is None or p.position_ms < before.position_ms):
            self._swing = self._cover = None
            return
        if frame.blocked or frame.hits != last.hits or frame.health != last.health:
            # Losing cover does not make an already-sent phase new again.
            self._cover = None
            return
        if not self._swing:
            return
        _, sent, action = self._swing
        now = frame.time_ms
        if not self._cover and now - sent <= 470 and frame.defense_cue != last.defense_cue:
            if (action == "parry" and frame.defense_cue == "counter" and self.options.parry_feedback
                    or action == "dodge" and frame.defense_cue == "perfect_dodge"
                    and p.length_ms and p.length_ms >= 3600 and p.hint_mask in (2, 3)):
                self._cover = now, p.position_ms
        if not self._cover:
            return
        age = now - self._cover[0]
        if action == "parry":
            if age > 530 or not e.distance_cm or e.distance_cm > 330:
                self._cover = None
        elif (age > 1700 or p.hint_mask not in (2, 3) or not p.length_ms
              or p.position_ms >= .55 * p.length_ms):
            self._cover = None

    def _body_reaction(self, enemy, frame, trigger, ordinary=False, speed=0):
        # A hint alone never supplies timing. An active move can contain
        # yellow and red strikes under the very same mixed hint.
        mask = enemy.pose.hint_mask
        block = mask == 1 or ordinary and mask in (None, 0)
        if (frame.flash in ("yellow", "red") and frame.flash_age_ms is not None
                and 0 <= frame.flash_age_ms <= 500 and len(frame.enemies) == 1
                and mask in (0, 3) and enemy.pose.position_ms is not None and enemy.pose.rate
                and frame.flash_age_ms <= enemy.pose.position_ms / enemy.pose.rate + 75):
            block = frame.flash == "yellow"
        choice = self._choose("yellow" if block else "red", frame)
        if choice is None:
            return None
        key = enemy.uid, enemy.instance, enemy.pose.montage, trigger
        if self._swing and self._swing[0] == key and frame.time_ms - self._swing[1] < 1250:
            # A fresh perfect dodge confirms the last pass ended. A second
            # measured rush inside one clip is not a duplicate of that pass.
            if trigger != "melee_dash" or self._evaded_at is None or self._evaded_at <= self._swing[1]:
                return None
        self._swing = key, frame.time_ms, choice[0]
        self._last_input = frame.time_ms
        self._damage_at = self._cover = None
        return Reaction(choice[0], enemy, round(enemy.pose.position_ms or 0), round(speed), trigger)

    def _unlit(self, frame, last):
        """No active per-UID light. Require corroborated motion or actual damage."""
        if (not self.options.adaptive_defense or not last
                or len(frame.enemies) != 1 or len(last.enemies) != 1):
            self._damage_at = None
            return None
        e, prev = frame.enemies[0], last.enemies[0]
        if ((e.uid, e.instance) != (prev.uid, prev.instance) or e.warning != "none"
                or prev.warning != "none" or not e.health or not e.position
                or frame.hits is None or last.hits is None or frame.hits < last.hits
                or not frame.health or not last.health or frame.health > last.health):
            self._damage_at = None
            return None
        damaged = frame.hits > last.hits and frame.health < last.health
        gap = None
        if damaged:
            if self._damage_at is not None and self._damage_at[0] == (e.uid, e.instance):
                gap = frame.time_ms - self._damage_at[1]
            self._damage_at = (e.uid, e.instance), frame.time_ms
        if frame.blocked or frame.time_ms - self._last_input < 415:
            return None
        if (not self._moves.active and not damaged and frame.hits == last.hits and frame.health == last.health
                and frame.level.startswith("Dun_")):
            # A prolonged perfect-dodge animation can end with an expanding
            # second impact. Its range exceeds the original melee reach.
            # An opening yellow can be parried. A later red pulse in the
            # very same motion still requires a dodge, even at medium range.
            new_red = (self._swing and self._swing[2] == "parry" and frame.flash == "red"
                       and frame.flash_age_ms is not None and 0 <= frame.flash_age_ms <= 460
                       and 730 <= frame.time_ms-self._swing[1] <= 1850)
            covered = (self._cover and self._swing[2] == "dodge" and frame.defense_cue == "perfect_dodge"
                       and frame.time_ms - self._cover[0] >= 780)
            if ((covered or new_red) and e.pose.hint_mask == 3
                    and e.distance_cm and e.distance_cm <= 900 and e.pose.length_ms
                    and e.pose.length_ms >= 3600
                    and .445 <= e.pose.position_ms / e.pose.length_ms <= .505
                    and advancing(e.pose, prev.pose, frame.time_ms-last.time_ms)):
                return self._body_reaction(e, frame, "expanding_follow")
            if (self._cover and self._swing[2] == "parry" and frame.time_ms - self._cover[0] >= 350
                    and resumed_melee(e, prev, frame, last, self._cover[1])):
                return self._body_reaction(e, frame, "resumed_melee", ordinary=True)
            late_dodge = self._evaded_at is not None and frame.time_ms - self._evaded_at >= 360
            if (e.distance_cm and 160 <= e.distance_cm <= (575 if late_dodge else 430) and attack_motion(e.pose)
                    and e.pose.melee_cm is None and advancing(e.pose, prev.pose, frame.time_ms - last.time_ms)
                    and (not frame.defense_cue or late_dodge and frame.defense_cue == "perfect_dodge")
                    and frame.time_ms - self._last_input >= 500):
                # A short follow-up rush can occur anywhere inside a long
                # combo. _inbound checks both reported and measured speed.
                speed = _inbound(e, prev, frame, last)
                if speed is None and late_dodge and e.pose.hint_mask == 3:
                    speed = incoming_combo(e, prev, frame, last)
                    if speed is not None:
                        return self._body_reaction(e, frame, "melee_dash", speed=speed)
                if (speed is not None and speed >= (650 if late_dodge else 1000)
                        and e.distance_cm - (.19 if late_dodge else .16) * speed <= 185):
                    return self._body_reaction(e, frame, "melee_dash", ordinary=True, speed=speed)
            if (self._swing and attack_motion(e.pose) and frame.time_ms - self._swing[1] <= 2400
                    and (not self._damage_at or frame.time_ms - self._damage_at[1] >= 175)
                    and returning_arm(e, prev, frame, last)):
                return self._body_reaction(e, frame, "returning_arm", ordinary=True)
            swing = melee_windup(e, prev, frame, last)
            if swing:
                return self._body_reaction(e, frame, *swing)
            if frame.can_move is True and frame.time_ms - self._last_input >= 700:
                if descending(e, prev, frame, last):
                    return self._body_reaction(e, frame, "landing", speed=-e.pose.vertical_speed)
                if turning_charge(e, prev, frame, last):
                    return self._body_reaction(e, frame, "turning_charge")
        if (not self.options.auto_dodge or frame.can_dodge is not True or frame.can_move is not True
                or frame.time_ms - self._last_input < 700):
            return None
        if not damaged and not frame.level.startswith("Dun_") and descending(e, prev, frame, last):
            self._last_input = frame.time_ms
            self._damage_at = None
            return Reaction("dodge", e, 0, round(-e.pose.vertical_speed), "landing")
        if (gap is None or not 65 <= gap <= 485 or not prev.position
                or dist(e.position, prev.position) > 45 or not frame.position or not last.position
                or dist(frame.position, last.position) > 40):
            return None
        self._last_input = frame.time_ms
        self._damage_at = None
        self._area = (e.uid, e.instance), e.position, e.position, frame.time_ms + 830
        return Reaction("dodge", e, round(gap), 0, "repeated_damage")

    def _on_move(self, frame):
        beat = self._moves.next_beat
        if not beat or frame.blocked or frame.time_ms - self._last_input < 310:
            return None
        impact, color, elapsed, eta = beat
        choice = self._choose(color, frame)
        if choice is None:
            return None
        enemy = frame.enemies[0]
        self._last_input = frame.time_ms
        self._moves.sent.add(impact)
        key = enemy.uid, enemy.instance, self._moves.clip, "move_window"
        self._swing = key, frame.time_ms, choice[0]
        self._cover = self._damage_at = None
        return Reaction(choice[0], enemy, elapsed, 0, "move_window", eta, move_clip=self._moves.clip)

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
                      and 0 < frame.time_ms - last.time_ms <= MAX_GAP_MS)
        self._last = frame
        self.ranged_pending = False
        self._sustained = False
        self._track_cover(frame, last if continuous else None)
        self.shooter = None
        volley = None
        if self.options.adaptive_defense and self.options.auto_dodge:
            self.crossfire.step(frame, last if continuous else None)
            volley = self._barrage.step(frame, last if continuous else None)
            if volley:
                self.shooter = volley[0]
        if self.options.adaptive_defense and (self.options.auto_parry or self.options.auto_dodge):
            self._moves.observe(frame, last if continuous else None, allow_dodge=self.options.auto_dodge)
            self.ranged_pending |= self._moves.reserve
        recovery = self._after_warning(frame, last if continuous else None)
        if recovery is None:
            recovery = self._on_move(frame)
        if self.options.adaptive_defense and self.options.auto_dodge:
            other = secondary_impact(frame)
            if other:
                source, elapsed, eta = other
                self.ranged_pending = True
                if (45 <= eta <= 270 and not self._moves.halt and recovery is None
                        and not frame.blocked and frame.can_dodge is True
                        and frame.time_ms - self._last_input >= 330):
                    self._last_input = frame.time_ms
                    clip = next(actor.motion for actor in frame.secondary if actor.instance == source)
                    recovery = Reaction("dodge", None, elapsed, 0, "off_target_move", eta, source, clip)
            covered = self._charge.step(frame, last if continuous else None)
            if (covered and not self._moves.active and recovery is None and not frame.blocked and frame.can_dodge is True
                    and frame.can_move is True and frame.time_ms - self._last_input >= 500):
                self._last_input = frame.time_ms
                recovery = Reaction("dodge", frame.enemies[0], 0, 0, "covered_charge")
            impact = self._landings.step(frame, last if continuous else None)
            self.ranged_pending |= self._landings.reserve
            if (impact and not self._moves.halt and recovery is None and not frame.blocked and frame.can_dodge is True
                    and frame.can_move is True and frame.defense_cue != "perfect_dodge"
                    and frame.time_ms - self._last_input >= 365):
                # A projectile can land after its owner leaves the target
                # list. Never assign this reaction to an unrelated enemy.
                body, eta = impact
                self._last_input = frame.time_ms
                recovery = Reaction("dodge", None, 0, 0, "incoming_ground", eta, body)
            if (self.crossfire.imminent and not self._moves.halt and recovery is None and not frame.blocked and frame.can_dodge is True
                    and frame.can_move is True and frame.defense_cue != "perfect_dodge"
                    and frame.time_ms - self._last_input >= 720):
                self._last_input = frame.time_ms
                recovery = Reaction("dodge", None, 0, 0, "nearby_channel",
                                    source_object=self.crossfire.imminent)
            if (self.crossfire.sidearm_due and not self._moves.reserve and recovery is None
                    and not frame.blocked and frame.can_move is True and frame.can_dodge is True
                    and frame.defense_cue != "perfect_dodge" and frame.time_ms - self._last_input >= 425
                    and not any(e.warning != "none" for e in frame.enemies)):
                self._last_input = frame.time_ms
                recovery = Reaction("dodge", None, 0, 0, "aimed_shot",
                                    source_object=self.crossfire.sidearm_due)
            if (volley and volley[1] and not self._moves.active and recovery is None
                    and frame.time_ms - self._last_input >= 425
                    and frame.can_dodge is True and frame.can_move is True and not frame.blocked):
                self._last_input = frame.time_ms
                recovery = Reaction("dodge", frame.enemies[0] if frame.enemies else None, 0, 0, "firing_cycle")
            danger = self._ground.step(frame, last if continuous else None, self._area is not None)
            if danger and recovery is None and frame.time_ms - self._last_input >= 710:
                self._last_input = frame.time_ms
                recovery = Reaction("dodge", frame.enemies[0], 0, 0, danger)
        if recovery is None:
            recovery = self._knockback(frame, last if continuous else None)
        if continuous and not self._moves.active and recovery is None:
            recovery = self._crossing(frame, last)
        if recovery is None:
            # Two actual health drops can still reveal a simultaneous
            # damage field while a known attack is playing.
            recovery = self._unlit(frame, last if continuous else None)
        else:
            self._damage_at = None
        old, self._warnings = self._warnings, {}
        shots = self._shots.step(frame, last if continuous else None, old) if self.options.adaptive_defense else {}
        candidates, close_red, inferred = [], [], []
        for enemy in frame.enemies:
            # On a calibrated multi-hit cast, one yellow warning only
            # describes the current beat. Do not answer it a second time.
            if self._moves.active and enemy.warning == "yellow":
                continue
            if enemy.health == 0:
                continue
            key = (enemy.uid, enemy.instance)
            w = old.get(key) if continuous else None
            if w is None or w.color != enemy.warning:
                # A visible color change also starts a new attack even if
                # the neutral frame in between was shorter than one poll.
                start = frame.time_ms if w and w.color in ("none", "yellow", "red", "blue") else None
                w = _Warning(enemy.warning, start, player_start=frame.position, enemy_start=enemy.position)
                if self.options.adaptive_defense and start is not None and w.color in ("yellow", "red"):
                    w.motion = Windup()
            self._warnings[key] = w
            distance = enemy.distance_cm
            shot = shots.get(key)
            if shot and distance is not None and isfinite(distance) and distance >= 0:
                # A projectile keeps its launch colour even if the light
                # disappears while it is in flight. Only delay this source.
                choice = self._choose(shot.color, frame)
                if choice and not frame.blocked:
                    if shot.eta_ms is not None and shot.eta_ms <= 225 and frame.time_ms - self._last_input >= 180:
                        candidates.append(Reaction(choice[0], replace(enemy, warning=shot.color),
                                                   round(frame.time_ms - shot.start), round(shot.speed),
                                                   "projectile", round(shot.eta_ms)))
                    else:
                        self.ranged_pending = True
                    continue
            if w.start is None or enemy.warning == "none":
                continue
            if distance is None or not isfinite(distance) or distance < 0:
                w.start = None
                continue
            closing = w.observe(frame.time_ms, distance, enemy.position)
            if w.motion:
                w.motion.observe(frame, enemy, last)
                # A stationary source can keep an area active long after a
                # dodge. Don't chase through it solely because a tap succeeded.
                if (self.options.auto_dodge and len(frame.enemies) == 1 and w.color == "red"
                        and w.responses and w.motion.valid and frame.time_ms - w.start >= 1750
                        and w.motion.closest <= CONTACT_CM and w.motion.peak_height <= 150
                        and all(dist(p.enemy, w.motion.first.enemy) <= 55 for p in w.motion.recent)):
                    self._sustained = True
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
            if w.motion and frame.time_ms - self._last_input >= 180:
                if (not w.responses and w.color in ("yellow", "red")
                        and rushing(enemy, frame, last, elapsed)):
                    candidates.append(Reaction(action, enemy, elapsed, round(closing), "incoming_dash"))
                    continue
                if not w.responses and turning_swing(enemy, frame, last, elapsed):
                    candidates.append(Reaction(action, enemy, elapsed, round(closing), "turning_swing"))
                    continue
                extra = w.motion.trigger(w, CONTACT_CM, LUNGE_LIMIT_CM)
                if extra is None and elapsed >= delay:
                    extra = reach_window(enemy, frame.position, w, elapsed)
                if extra in ("far", "planted") and self._shots.awaiting_launch(enemy, frame.time_ms, elapsed):
                    self.ranged_pending = True
                elif extra:
                    inferred.append(Reaction(action, enemy, elapsed, round(closing), extra))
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
            if recovery is not None or not inferred:
                return recovery
            candidates = inferred
        if close_red and any(r.enemy.warning == "yellow" for r in candidates):
            candidates.extend(close_red)
        # One dodge can answer simultaneous red and yellow warnings. Do not
        # replay a lower priority press on the next poll.
        priority = {"red": 0, "yellow": 1, "blue": 2}
        result = min(candidates, key=lambda r: (priority[r.enemy.warning], r.enemy.distance_cm, r.enemy.uid))
        self._last_input = frame.time_ms
        for item in candidates:
            enemy = item.enemy
            warning = self._warnings[enemy.uid, enemy.instance]
            self._shots.consume((enemy.uid, enemy.instance))
            if warning.color != enemy.warning:
                continue
            if (self.options.parry_feedback and item is result and item.action == "parry"
                    and warning.motion and warning.responses == 0):
                warning.motion.parry_at = frame.time_ms
            warning.mark_response(frame.time_ms)
        return result
