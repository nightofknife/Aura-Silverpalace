"""Measure horizontal reach and inbound motion from same-frame collision geometry."""
from math import dist, hypot, sqrt


def number(v):
    return type(v) in (int, float) and -1e9 < v < 1e9


def vector(v):
    return isinstance(v, (list, tuple)) and len(v) == 3 and all(number(n) for n in v)


def melee_gap(actor, center, timeline):
    """Plan against a large blocking hull. The original centre is still used for defence."""
    shapes = actor.get("capsules")
    radius, height = timeline.get("player_radius_cm"), timeline.get("player_half_height_cm")
    if (not isinstance(shapes, list) or not 1 <= len(shapes) <= 32
            or not number(radius) or not number(height) or not 10 <= radius <= height <= 500):
        return None
    nearest = None
    large = False
    for item in shapes:
        if not isinstance(item, dict):
            return None
        xyz, axis, r, h = (item.get(k) for k in ("center_cm", "up", "radius_cm", "half_height_cm"))
        if (not vector(xyz) or not vector(axis) or not number(r) or not number(h)
                or not 10 <= r <= h <= 3000 or not .97 <= hypot(*axis) <= 1.03
                or dist(xyz, actor["position_cm"]) > 6000):
            return None
        large |= r >= radius * 2
        # Collapse a capsule to its finite spine. Project on it in 3D so a
        # tilted or airborne limb cannot count as contact merely by XY.
        half = h - r
        along = sum((q-x)*v for q, x, v in zip(center, xyz, axis))
        t = max(-half, min(half, along))
        x, y, z = (q+t*v-p for q, v, p in zip(xyz, axis, center))
        above = max(0., abs(z) - height)
        if above > r:
            continue
        gap = max(0., hypot(x, y) - sqrt(max(0., r*r - above*above)))
        if nearest is None or gap < nearest:
            nearest = gap
    # Keep the character's own radius in the configured reach budget.
    return nearest + radius if large and nearest is not None else None


def actor_sample(timeline, actors):
    """A capped summon pool can coexist with a complete actor observation."""
    n, summons, failed = (timeline.get(k) for k in ("actor_count", "summon_count", "failed"))
    if "actors_complete" in timeline:
        failed = timeline.get("actor_failed", failed)
        return (timeline["actors_complete"] is True and type(failed) is int and failed == 0
                and type(n) is int and 0 <= n <= 12 and len(actors) == n + 1
                and all(vector(a.get("position_cm")) for a in actors))
    if timeline.get("complete") is True:
        return True
    if (timeline.get("complete") is not False or type(n) is not int or not 0 < n <= 12
            or len(actors) != n + 1 or type(summons) is not int or summons <= 48
            or type(failed) is not int or failed != 0):
        return False
    # Only the dungeon schema with explicit shapes has this independent
    # actor count. Never loosen the complete-frame requirement for projectiles.
    return all(isinstance(a.get("capsules"), list) and vector(a.get("position_cm"))
               and all(v is None or type(v) is int and 0 <= v <= 6
                       for v in (a.get("montage_notices"), a.get("sequence_notices")))
               for a in actors)


def spawning(enemy):
    clip = enemy.pose and enemy.pose.montage
    return bool(clip and any(t.endswith(("born", "spawn")) for t in clip.casefold().split("_")))


def descending(enemy, prev, frame, last):
    """A large vertical drop with the projected landing on our lane."""
    pose = enemy.pose
    if (not pose or not prev.pose or not enemy.position or not prev.position or not frame.position
            or not pose.velocity or pose.vertical_speed is None or pose.vertical_speed > -330
            or enemy.height_cm is None or not 260 <= enemy.height_cm <= 1300
            or prev.height_cm is None or prev.height_cm <= enemy.height_cm
            or enemy.distance_cm is None or enemy.distance_cm > 1050):
        return False
    dt = frame.time_ms - last.time_ms
    if not 8 <= dt <= 120:
        return False
    dx, dy = (q-p for q, p in zip(enemy.position, frame.position))
    vx, vy = pose.velocity
    # The current downward velocity is often small at the apex. Confirm
    # the path in XY using measured motion before reacting from farther out.
    if hypot(dx, dy) < 365:
        return True
    t = max(0., min(.20, -(dx*vx+dy*vy) / max(1., vx*vx+vy*vy)))
    measured = tuple((q-p)*1000/dt for q, p in zip(enemy.position, prev.position))
    return (t > 0 and hypot(dx+t*vx, dy+t*vy) <= 320
            and hypot(dx+t*measured[0], dy+t*measured[1]) <= 390)


def turning_charge(enemy, prev, frame, last):
    """A large moving body pivots toward us even while its origin travels away."""
    pose, before = enemy.pose, prev.pose
    if (not pose or not before or not pose.velocity or not before.velocity or pose.melee_cm is None
            or enemy.height_cm is None or abs(enemy.height_cm) > 150
            or enemy.distance_cm is None or not 100 <= enemy.distance_cm <= 800
            or not frame.position or not prev.position or not enemy.position):
        return False
    dt = frame.time_ms - last.time_ms
    speed = hypot(*pose.velocity)
    if not 9 <= dt <= 115 or speed < 660 or speed < hypot(*before.velocity) * .98:
        return False
    x, y = (p-q for p, q in zip(frame.position, enemy.position))
    old, new = before.forward, pose.forward
    side = new[0]*y-new[1]*x
    turn = old[0]*new[1]-old[1]*new[0]
    # A turning direction and a swept angle are both required. Camera and
    # player rotation alone cannot trigger a reaction.
    return (turn * side > 0 and .0032 * dt <= abs(turn) <= .98
            and -.65 * enemy.distance_cm <= new[0]*x+new[1]*y <= .95 * enemy.distance_cm)


def advancing(pose, before, dt):
    """A continuing animation, excluding restarts, stalled time and cuts."""
    return (pose and before and pose.montage and pose.montage == before.montage
            and pose.rate and pose.position_ms is not None and before.position_ms is not None
            and 0 < pose.position_ms - before.position_ms <= dt*pose.rate*3 + 24)


def incoming_combo(enemy, prev, frame, last):
    """A returning rush may be under way while the mesh still faces away."""
    p = enemy.pose
    dt = frame.time_ms - last.time_ms
    if (not 10 <= dt <= 105 or not p or not p.velocity or not prev.position
            or not frame.position or not enemy.position or not enemy.distance_cm
            or enemy.height_cm is None or abs(enemy.height_cm) > 120
            or prev.height_cm is None or abs(prev.height_cm) > 120):
        return None
    # Both independently measured paths must point directly at the role.
    # Use the same current player position for both, so a return by the
    # player alone cannot make the attacker appear to charge.
    dx, dy = (a-b for a, b in zip(frame.position, enemy.position))
    ux, uy = dx / enemy.distance_cm, dy / enemy.distance_cm
    measured = tuple((a-b)*1000/dt for a, b in zip(enemy.position, prev.position))
    speed = float("inf")
    for vx, vy in (p.velocity, measured):
        approach = ux*vx + uy*vy
        if approach < .95*hypot(vx, vy):
            return None
        speed = min(speed, approach)
    if speed >= 1100 and enemy.distance_cm - .20 * speed <= 185:
        return speed


def resumed_melee(enemy, prev, frame, last, start_ms):
    """After hit-stop, wait for renewed limb or body motion before guarding again."""
    pose, before = enemy.pose, prev.pose
    dt = frame.time_ms - last.time_ms
    if (not advancing(pose, before, dt) or pose.position_ms < start_ms + 140
            or not enemy.position or not frame.position or not enemy.distance_cm
            or enemy.distance_cm > 245 or enemy.height_cm is None or abs(enemy.height_cm) > 110):
        return False
    dx, dy = (p-q for p, q in zip(frame.position, enemy.position))
    if dx*pose.forward[0] + dy*pose.forward[1] < .8 * enemy.distance_cm:
        return False
    if pose.velocity and hypot(*pose.velocity) >= 140:
        return True
    return any(a and b and dist(a, b) >= max(8, dt * .45)
               for a, b in ((before.left, pose.left), (before.right, pose.right)))


def returning_arm(enemy, prev, frame, last):
    """An already defended combination can continue well after its light disappears."""
    p, before = enemy.pose, prev.pose
    dt = frame.time_ms - last.time_ms
    if (not advancing(p, before, dt) or not 10 <= dt <= 105 or not p.length_ms
            or not enemy.position or not prev.position or not frame.position or not last.position
            or not enemy.distance_cm or enemy.distance_cm > 205 or p.melee_cm is not None
            or p.position_ms < 800 or enemy.height_cm is None or abs(enemy.height_cm) > 110):
        return False
    fx, fy = p.forward
    dx, dy = (a-b for a, b in zip(frame.position, enemy.position))
    if fx*dx + fy*dy < .85 * enemy.distance_cm:
        return False
    # Local coordinates exclude our approach, the attacker's lunge, and turning.
    def local(point, actor):
        x, y = (q-a for q, a in zip(point, actor.position))
        ux, uy = actor.pose.forward
        return x*ux + y*uy, abs(x*uy - y*ux), point[2]

    for old, new, offhand in ((before.left, p.left, p.right), (before.right, p.right, p.left)):
        if not old or not new:
            continue
        x0, y0, z0 = local(old, prev)
        x, y, z = local(new, enemy)
        # A drawn-back arm advances from the flank through the torso plane,
        # or a raised hand drops across the body into a downward strike.
        if min(y0, y) >= 34 and x0 < -10 <= x and x-x0 >= .08*dt:
            return True
        if (frame.can_move is not True or last.can_move is not True or prev.height_cm is None
                or abs(enemy.height_cm-prev.height_cm) >= 12):
            continue
        if (offhand and x > 20 and z - offhand[2] >= 35 and y0-y >= 8 and z-z0 >= 6
                or x >= 10 and max(y, y0) >= 30 and z0-z >= max(22, .40*dt)):
            return True
    return False


def melee_windup(enemy, prev, frame, last):
    """Estimate first and follow-up windows on the current animation clock."""
    pose, before = enemy.pose, prev.pose
    # A locked-on red windup can pivot into a dash faster than two polls.
    # Require both samples to face us while the gap is already closing.
    if (advancing(pose, before, frame.time_ms - last.time_ms) and pose.hint_mask in (2, 3)
            and pose.hint_mask == before.hint_mask and pose.melee_cm is None
            and pose.length_ms and 1900 <= pose.length_ms <= 4000
            and .23 <= pose.position_ms / pose.length_ms <= .31
            and any(p.startswith("attack") or p.endswith("attack") for p in pose.montage.casefold().split("_"))
            and enemy.distance_cm and 285 < enemy.distance_cm <= 780 and prev.distance_cm
            and prev.distance_cm >= enemy.distance_cm and enemy.height_cm is not None
            and abs(enemy.height_cm) < 100 and pose.velocity and hypot(*pose.velocity) <= 250
            and enemy.position and prev.position and frame.position and last.position):
        def aligned(e, f):
            return sum((p-q)*v for p, q, v in zip(f.position, e.position, e.pose.forward)) >= .90*e.distance_cm
        if aligned(enemy, frame) and aligned(prev, last):
            return "aimed_lunge", False
    if (not advancing(pose, before, frame.time_ms - last.time_ms)
            or not pose.left or not pose.right or not pose.length_ms
            or not 1300 <= pose.length_ms <= 5600 or pose.melee_cm is not None
            or not enemy.position or not frame.position or enemy.distance_cm is None
            or not 50 <= enemy.distance_cm <= 285 or enemy.height_cm is None or abs(enemy.height_cm) > 110):
        return False
    parts = pose.montage.casefold().split("_")
    melee = any(t.startswith(("attack", "strike")) or t.endswith("attack") for t in parts)
    if "a" not in parts or not (melee or any(t.startswith(("jump", "slam", "ultimate")) for t in parts)):
        return False
    fx, fy = pose.forward
    dx, dy = (p-q for p, q in zip(frame.position, enemy.position))
    if dx*fx + dy*fy < .86*enemy.distance_cm:
        return False
    # Read the actual phase; pauses and time dilation don't advance it.
    progress = pose.position_ms / pose.length_ms
    if min(dist(h[:2], frame.position) for h in (pose.left, pose.right)) >= 285:
        return None
    start = .235 if pose.length_ms < 4000 or not melee else .275
    if melee and pose.hint_mask == 1 and progress < .30 and pose.velocity and hypot(*pose.velocity) < 260:
        # A narrow, staggered guard can persist through the early alert.
        # Wait for the stance to open or the attacker to commit to motion.
        hands = [(h[0]-enemy.position[0], h[1]-enemy.position[1]) for h in (pose.left, pose.right)]
        reach = [x*fx + y*fy for x, y in hands]
        if min(reach) < -15 and max(reach) > 25 and max(abs(x*fy-y*fx) for x, y in hands) < 20:
            return None
    if start <= progress <= .35:
        return ("melee_windup", melee)
    if .455 <= progress <= .525 and pose.length_ms >= 2300:
        return ("melee_follow", melee)
    return None
