"""Per-hit evidence from the same observation as the HP change.

The active battle list is not the attacker list. A skill animation or nearby
landing can suggest a source, but cannot substitute for a game damage receipt.
"""
from collections import deque
from math import dist, hypot

from .body import actor_sample, number, vector


def _rows(data, name, limit):
    rows = data.get(name)
    if isinstance(rows, list) and len(rows) <= limit and all(isinstance(x, dict) for x in rows):
        return rows
    return []


def _attack(clip):
    if isinstance(clip, str) and 0 < len(clip) <= 96:
        parts = clip.casefold().split("_")
        return "a" in parts or any(token.startswith(("attack", "shoot", "strike")) for token in parts)
    return False


def _actors(timeline):
    rows = _rows(timeline, "actors", 13)
    if not rows or not actor_sample(timeline, rows):
        return []
    return [a for a in rows if a.get("actor_id") not in (None, "self") and vector(a.get("position_cm"))]


def _summons(timeline):
    seen = {}
    for b in _rows(timeline, "bodies", 48):
        name, pos = b.get("actor"), b.get("position_cm")
        if (b.get("source") != "summon" or not isinstance(name, str) or not 0 < len(name) <= 96
                or b.get("linked_id") == "self" or b.get("hidden") is not False
                or not vector(pos) or not any(pos)):
            continue
        # Pooled or duplicated names cannot support a reliable motion match.
        seen[name] = b if name not in seen else None
    return {k: v for k, v in seen.items() if v}


def _motion(before, current, dt):
    if not 5 <= dt <= 150:
        return None
    p, q = before["position_cm"], current["position_cm"]
    if (before.get("linked_id") != current.get("linked_id") or dist(p, q) > 16 * dt
            or number(before.get("age_s")) and number(current.get("age_s"))
            and current["age_s"] < before["age_s"]):
        return None
    return tuple(1000 * (end-start) / dt for start, end in zip(p, q))


class DamageTrace:
    """Hold a bounded half second of raw frames. Do geometry only on damage."""
    def __init__(self):
        self.history = deque(maxlen=36)
        self._ongoing = {}

    def reset(self):
        self.history.clear()
        self._ongoing.clear()

    def observe(self, now, center, timeline):
        if (not number(now) or not vector(center) or not isinstance(timeline, dict)
                or timeline.get("available") is not True):
            self.reset()
            return
        if self.history and not 0 < now - self.history[-1][0] <= 150:
            self.reset()
        self.history.append((now, center, timeline))
        while self.history and now - self.history[0][0] > 550:
            self.history.popleft()

        # Keep only the timing metadata of an interrupted loop or windup.
        # Several seconds of hit overlays can hide one uninterrupted cast.
        old, self._ongoing = self._ongoing, {}
        actors = _actors(timeline)
        keys = [str(a["actor_id"]) for a in actors]
        for key, a in zip(keys, actors):
            if keys.count(key) != 1:
                continue
            clip = a.get("montage")
            if not isinstance(clip, str):
                continue
            tokens = clip.lower().split("_")
            if _attack(clip) and any(part.endswith(("loop", "start")) for part in tokens):
                pos, length, rate, scale = (a.get(k) for k in ("position_s", "length_s", "rate", "scale"))
                if (all(number(v) for v in (pos, length, rate, scale))
                        and 0 <= pos < length <= 120 and 0 < rate <= 10 and 0 < scale <= 10):
                    expires = now + min(3500, 1000 * (length-pos) / (rate*scale))
                    self._ongoing[key] = clip, now, expires, a["position_cm"], a.get("secondary_id")
            elif key in old and "h" in tokens and any("hit" in part for part in tokens):
                _, _, expires, origin, other = old[key]
                if now <= expires and a.get("secondary_id") == other and dist(a["position_cm"], origin) < 225:
                    self._ongoing[key] = old[key]

    def _actor_evidence(self):
        now, center, timeline = self.history[-1]
        rows = _actors(timeline)
        for a in rows:
            key = str(a["actor_id"])
            p = a["position_cm"]
            dx, dy = center[0] - p[0], center[1] - p[1]
            forward = a.get("forward")
            distance = hypot(dx, dy)
            facing = (round((dx*forward[0] + dy*forward[1]) / distance, 3)
                      if distance and vector(forward) else None)
            clip = a.get("montage")
            active, ago, descent = None, None, 0.
            # Impact overlays can hide an ongoing attack for a few frames.
            # Never transfer history between two actors sharing a template.
            anchor = p
            for t, _, sample in reversed(self.history):
                group = [entry for entry in _actors(sample) if str(entry["actor_id"]) == key]
                if len(group) != 1 or dist(group[0]["position_cm"], anchor) > 750:
                    break
                anchor = group[0]["position_cm"]
                motion = group[0].get("montage")
                if active is None and _attack(motion):
                    active, ago = motion, round(now-t)
                if now-t <= 260:
                    descent = max(descent, anchor[2] - p[2])
                elif active is not None:
                    break
            covered = active is None and key in self._ongoing
            if covered:
                active, then, *_ = self._ongoing[key]
                ago = round(now-then)
            yield dict(instance=key, montage=clip, attack=active, attack_age_ms=ago, overlay=covered,
                       position_s=a.get("position_s"), distance_cm=round(distance, 1), facing=facing,
                       height_cm=round(p[2]-center[2], 1), descent_cm=round(descent, 1))

    def _body_evidence(self):
        if len(self.history) < 3:
            return
        now, center, sample = self.history[-1]
        mid, _, b = self.history[-2]
        prior, _, a = self.history[-3]
        left, right = _summons(a), _summons(b)
        half = sample.get("player_half_height_cm")
        for name, body in _summons(sample).items():
            if name not in right or name not in left:
                continue
            first = _motion(left[name], right[name], mid-prior)
            last = _motion(right[name], body, now-mid)
            if first is None or last is None:
                continue
            pos = body["position_cm"]
            xy = dist(center[:2], pos[:2])
            if xy > 550:
                continue
            # Some projectiles have zero reported velocity and inactive
            # component flags throughout a real flight. Track their positions.
            landed = (number(half) and 0 < half <= 500 and abs(pos[2]-center[2]+half) <= 80
                      and first[2] < -220 and last[2] > first[2] * .8)
            crossing = (number(half) and abs(pos[2]-center[2]) < half+90 and xy < 165
                        and hypot(*first) > 350 and dist(right[name]["position_cm"], center) > dist(pos, center))
            if landed or crossing:
                yield dict(actor=name, linked_id=body.get("linked_id"), distance_cm=round(xy, 1),
                           instigator_id=body.get("instigator_id"), owner_id=body.get("owner_id"),
                           motion="landing" if landed else "inbound", speed_before_cm_s=round(hypot(*first)))

    @staticmethod
    def _lead(actors, bodies):
        """A lead for inspection, never a damage receipt. Preserve alternatives."""
        if bodies:
            if len(bodies) == 1:
                body = bodies[0]
                return dict(kind=body["motion"], object=body["actor"], instance=body["linked_id"])
            return None
        moves = [a for a in actors if a["attack"]]
        near = [a for a in moves if a["distance_cm"] <= 330 and abs(a["height_cm"]) < 200]
        falling = [a for a in moves if a["descent_cm"] > 350 and abs(a["height_cm"]) < 165]
        if len(moves) == 1:
            a, kind = moves[0], "only_observed_attack"
        elif len(near) == 1 and not falling:
            a, kind = near[0], "nearby_attack"
        elif len(falling) == 1 and not near:
            a, kind = falling[0], "descending_actor"
        else:
            return None
        return dict(kind=kind, instance=a["instance"], attack=a["attack"])

    def evidence(self):
        result = dict(status="unknown", confirmed=False, lead=None, actors=[], bodies=[],
                      actors_complete=False, summons_complete=False, hints=[], damage_recording=None)
        if not self.history:
            return result
        raw = self.history[-1][2]
        actors = list(self._actor_evidence())
        bodies = list(self._body_evidence())
        count = sum(a["attack"] is not None for a in actors) + len(bodies)
        result.update(status="ambiguous" if count > 1 else "candidate" if count else "unknown",
                      actors=actors, bodies=bodies, lead=self._lead(actors, bodies),
                      actors_complete=actor_sample(raw, _rows(raw, "actors", 13)),
                      summons_complete=raw.get("summons_complete", raw.get("complete")) is True,
                      hints=_rows(raw, "hints", 12), damage_recording=raw.get("damage_recording"))
        return result


def describe_damage(before, after, evidence):
    """A concise line for the run log; certainty is never inferred from the target."""
    count = before-after
    lead = evidence.get("lead")
    uncertain = evidence.get("status") == "ambiguous"
    names = []
    for a in evidence.get("actors", ()):
        if a.get("attack"):
            name = a["attack"].split("_C_")[-1].removesuffix("_Montage")
            names.append(f"{a['instance']} {name}")
    for b in evidence.get("bodies", ()):
        names.append(b["actor"])
    if not names:
        return f"生命 {before} → {after}  扣血 {count}  来源未知"
    prefix = "多项候选" if uncertain else "候选"
    if uncertain and lead:
        focus = lead.get("object") or lead.get("instance")
        prefix += f"（优先核对 {focus}）"
    return f"生命 {before} → {after}  扣血 {count}  {prefix} " + "、".join(names)
