"""Use optional, co-sampled animation and world-space kinematics. All angles in degrees."""
from dataclasses import dataclass
from math import dist, hypot

from .body import actor_sample, melee_gap, number, vector


@dataclass(frozen=True, slots=True)
class Pose:
    forward: tuple[float, float]
    montage: str | None
    position_ms: float | None
    rate: float | None
    left: tuple[float, float, float] | None
    right: tuple[float, float, float] | None
    velocity: tuple[float, float] | None = None
    vertical_speed: float | None = None
    melee_cm: float | None = None
    length_ms: float | None = None
    hint_mask: int | None = None


def _clip(a):
    clip = a.get("montage")
    t, length, rate, scale = (a.get(k) for k in ("position_s", "length_s", "rate", "scale"))
    if (not isinstance(clip, str) or not 0 < len(clip) <= 96
            or not all(number(v) for v in (t, length, rate, scale))
            or not 0 <= t <= length <= 120 or not 0 < rate <= 10 or not 0 < scale <= 10):
        return None, None, None
    return clip, t * 1000, rate * scale


def _hint(timeline, uid, instance):
    rows = timeline.get("hints")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    h = rows[0]
    if (h.get("uid") == str(uid) and h.get("instance_id") == instance
            and type(h.get("mask")) is int and 0 <= h["mask"] <= 7):
        return h["mask"]


def _pose(actor, center, timeline, uid):
    facing = actor.get("forward")
    if not vector(facing) or not .8 <= hypot(*facing[:2]) <= 1.01:
        return None

    def hand(key):
        point = actor.get(key)
        if vector(point) and 5 < dist(point, actor["position_cm"]) < 700:
            return tuple(point)

    v = actor.get("velocity_cm_s")
    clip = _clip(actor)
    return Pose(tuple(facing[:2]), *clip, hand("left_cm"), hand("right_cm"),
                tuple(v[:2]) if vector(v) and hypot(*v[:2]) <= 15000 else None,
                v[2] if vector(v) and abs(v[2]) <= 15000 else None,
                melee_gap(actor, center, timeline), actor["length_s"] * 1000 if clip[0] else None,
                _hint(timeline, uid, actor.get("actor_id")))


def _reply(actor):
    clip, _, _ = _clip(actor)
    if not clip:
        return None
    tokens = clip.casefold().split("_")
    if "perfectdodge" in tokens:
        return "perfect_dodge"
    if ("stepcounter" in tokens or "stepspecialcounter" in tokens) and "atk" not in tokens:
        return "counter"
    return None


def match_actors(timeline, enemies, center):
    """Actor IDs can be shared by several enemies. Require an unambiguous position match."""
    if (not isinstance(timeline, dict) or timeline.get("available") is not True
            or not vector(center)):
        return {}, None
    actors = timeline.get("actors")
    if (not isinstance(actors, list) or len(actors) > 13 or not all(isinstance(a, dict) for a in actors)
            or not actor_sample(timeline, actors)):
        return {}, None
    hero = [a for a in actors if a.get("actor_id") == "self"]
    if len(hero) != 1 or not vector(hero[0].get("position_cm")) or dist(hero[0]["position_cm"], center) > 3:
        return {}, None
    matches = {}
    for i, actor in enumerate(actors):
        xyz = actor.get("position_cm")
        if not vector(xyz):
            continue
        ids = [e.uid for e in enemies if actor.get("actor_id") == str(e.instance) and e.position
               and e.height_cm is not None and dist(xyz, (*e.position, center[2] + e.height_cm)) <= 3]
        if len(ids) == 1:
            matches.setdefault(ids[0], []).append(i)
    return {uid: _pose(actors[ids[0]], center, timeline, uid) for uid, ids in matches.items() if len(ids) == 1}, _reply(hero[0])


def _axis(enemy, player):
    """Signed position relative to the attacker's forward ray, in cm."""
    if not enemy.pose or not enemy.position or not player:
        return None
    fx, fy = enemy.pose.forward
    x, y = player[0] - enemy.position[0], player[1] - enemy.position[1]
    return fx * x + fy * y, fx * y - fy * x


def escape_bearing(enemy, player, previous_side):
    """Keep circling away from the line of fire when clearing a prolonged cast."""
    offset = 135 if enemy.distance_cm < 750 else 90 if enemy.distance_cm < 900 else 65
    axis = _axis(enemy, player)
    if axis is None:
        return enemy.bearing_deg + offset, None
    forward, lateral = axis
    # An attacker can turn during a cast. Choose the shorter way out from
    # the actual side, then keep it through centreline jitter and the flank.
    side = previous_side or 1
    if forward > 0 and abs(lateral) > 35:
        side = -1 if lateral > 0 else 1
    return enemy.bearing_deg + side * offset, side


def _inbound(enemy, before, frame, previous):
    """Require both the reported velocity and motion of the attacker toward us."""
    axis = _axis(enemy, frame.position)
    if (axis is None or not before or not before.position or not enemy.pose.velocity
            or not enemy.pose.montage or not enemy.distance_cm or axis[0] < .82 * enemy.distance_cm
            or enemy.height_cm is None or abs(enemy.height_cm) > 170
            or before.height_cm is None or abs(before.height_cm) > 170):
        return None
    dt = frame.time_ms - previous.time_ms
    if not 10 <= dt <= 105:
        return None
    x, y = enemy.position
    ux = (frame.position[0] - x) / enemy.distance_cm
    uy = (frame.position[1] - y) / enemy.distance_cm
    vx, vy = enemy.pose.velocity
    live = ux * vx + uy * vy
    motion = (ux * (x - before.position[0]) + uy * (y - before.position[1])) * 1000 / dt
    return min(live, motion)


def rushing(enemy, frame, previous, elapsed):
    if (not previous or not 25 <= elapsed <= 310 or not 80 <= enemy.distance_cm <= 475
            or frame.hits != previous.hits or frame.health != previous.health):
        return False
    prev = next((e for e in previous.enemies if (e.uid, e.instance) == (enemy.uid, enemy.instance)), None)
    if not prev or prev.warning != enemy.warning:
        return False
    if (not enemy.pose or not enemy.pose.montage or not enemy.pose.rate
            or enemy.pose.position_ms is None or enemy.pose.position_ms / enemy.pose.rate > 420):
        return False
    speed = _inbound(enemy, prev, frame, previous)
    return speed is not None and speed >= 1250 and enemy.distance_cm - .15 * speed <= 205


def closing_hand(enemy, prev, player, dt):
    """Measure the hand against a fixed character position, not our own forward step."""
    if not (enemy.pose and prev.pose and player and 12 <= dt <= 95):
        return False
    for a, b in ((prev.pose.left, enemy.pose.left), (prev.pose.right, enemy.pose.right)):
        if not a or not b:
            continue
        before, now = dist(player, a[:2]), dist(player, b[:2])
        reduction = before - now
        if (now <= 230 and 30 <= reduction <= 210 and reduction >= .64 * dt
                and reduction >= .53 * dist(a, b)):
            return True
    return False


def sudden_turn(enemy, prev, frame, previous):
    """A close-range windup can start without a colour change."""
    pose = enemy.pose
    if (not prev.pose or not pose or not pose.montage or pose.montage == prev.pose.montage
            or pose.position_ms is None or not 0 < pose.position_ms <= 140
            or enemy.distance_cm is None or not 65 <= enemy.distance_cm <= 265):
        return False
    axis = _axis(prev, previous.position)
    if not axis or prev.distance_cm is None or axis[0] > .72 * prev.distance_cm:
        return False
    after = _axis(enemy, frame.position)
    return (after and after[0] >= .91 * enemy.distance_cm and pose.velocity
            and hypot(*pose.velocity) >= 370 and dist(enemy.position, prev.position) >= 22
            and closing_hand(enemy, prev, frame.position, frame.time_ms - previous.time_ms))


def continued_swing(enemy, prev, frame, previous, initial):
    """After a counter, allow a covered montage to resume but reject restarts."""
    if not (initial and initial.montage and prev and prev.pose and enemy.pose
            and initial.montage == prev.pose.montage == enemy.pose.montage
            and enemy.distance_cm is not None and 75 <= enemy.distance_cm <= 330
            and enemy.height_cm is not None and abs(enemy.height_cm) < 145):
        return False
    dt = frame.time_ms - previous.time_ms
    axis = _axis(enemy, frame.position)
    return bool(axis and axis[0] >= .74 * enemy.distance_cm
                and enemy.pose.position_ms >= initial.position_ms + 300
                and 0 < enemy.pose.position_ms - prev.pose.position_ms <= dt * enemy.pose.rate * 3 + 24
                and closing_hand(enemy, prev, frame.position, dt))


def attack_motion(pose):
    # Generic animation role only. Do not key timings by character, move number or level.
    return bool(pose and pose.montage and any(t.startswith("attack") or t.endswith("attack")
                                               for t in pose.montage.casefold().split("_")))


def opening_burst(enemy, prev, frame, previous):
    """A new unlit melee attack during hit-stop may advance just a few animation ms."""
    pose = enemy.pose
    if (not attack_motion(pose) or not prev.pose or pose.montage == prev.pose.montage
            or pose.position_ms is None or not 0 < pose.position_ms <= 95
            or not pose.velocity or not 800 <= hypot(*pose.velocity) <= 4200
            or enemy.distance_cm is None or not 70 <= enemy.distance_cm <= 235
            or enemy.height_cm is None or abs(enemy.height_cm) > 145
            or not 8 <= frame.time_ms - previous.time_ms <= 100):
        return False
    axis = _axis(enemy, frame.position)
    if not axis or axis[0] < .90 * enemy.distance_cm:
        return False
    for a, b in ((prev.pose.left, pose.left), (prev.pose.right, pose.right)):
        if not a or not b:
            continue
        travel = dist(a, b)
        closing = dist(a[:2], frame.position) - dist(b[:2], frame.position)
        if 7 <= travel <= 175 and closing >= max(4, .43 * travel):
            return True
    return False


def turning_swing(enemy, frame, previous, elapsed):
    if (not previous or not 55 <= elapsed <= 235 or enemy.warning != "yellow"
            or not attack_motion(enemy.pose) or not 180 <= enemy.distance_cm <= 340
            or enemy.height_cm is None or abs(enemy.height_cm) > 155):
        return False
    prev = next((e for e in previous.enemies if (e.uid, e.instance) == (enemy.uid, enemy.instance)), None)
    if (not prev or not prev.pose or prev.pose.montage != enemy.pose.montage or not prev.distance_cm
            or prev.warning != "yellow" or not enemy.pose.position_ms or not prev.pose.position_ms
            or enemy.pose.position_ms <= prev.pose.position_ms):
        return False
    start, finish = _axis(prev, previous.position), _axis(enemy, frame.position)
    return bool(start and finish and finish[0] >= .92 * enemy.distance_cm
                and finish[0] / enemy.distance_cm - start[0] / prev.distance_cm >= .04
                and closing_hand(enemy, prev, frame.position, frame.time_ms-previous.time_ms))


def reach_window(enemy, player, warning, elapsed):
    """Use the actual projected arm span when centre distance understates reach."""
    pose = enemy.pose
    axis = _axis(enemy, player)
    if (not axis or enemy.warning != "yellow" or enemy.height_cm is None or abs(enemy.height_cm) > 135
            or not 215 < enemy.distance_cm <= 460 or axis[0] <= 0 or abs(axis[1]) > 85
            or not pose.left or not pose.right):
        return None
    # Reject missing sockets, outliers and a recycling pose far from contact.
    hands = pose.left[:2], pose.right[:2]
    span = max(dist(hand, enemy.position) for hand in hands)
    near = min(dist(hand, player) for hand in hands)
    boundary = enemy.distance_cm <= 260 and warning.motion.closest <= 215 and attack_motion(pose)
    if not (50 if boundary else 115) <= span <= 475 or near >= enemy.distance_cm - 35:
        return None
    if not warning.responses and 335 <= elapsed <= 540 and near <= 210:
        return "extended_reach"
    counter = warning.motion.counter_at
    if (counter is not None and warning.responses == 1 and 1200 <= elapsed <= 1590
            and 570 <= warning.start + elapsed - counter <= 900 and span >= 180
            and near <= 340 and near < enemy.distance_cm * .91):
        return "extended_return"
    return None
