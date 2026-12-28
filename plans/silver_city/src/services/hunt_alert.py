"""Overworld patrol profiles and conservative approach geometry, in UE centimetres."""
from functools import lru_cache
import json
from math import atan2, cos, degrees, dist, radians, sin
from pathlib import Path

INDEX = Path(__file__).resolve().parents[2] / "data/hunt-atlas/alert.json"


class AlertTrend:
    """Short-lived per-actor evidence. Never treat an alert value as combat."""
    def __init__(self, cluster, emit=None):
        self.cluster, self.emit = cluster, emit
        self.previous = {}
        self.last = None
        self.clear_decline()

    def clear_decline(self):
        self._declining = None
        self._settled = None

    def should_reposition(self, now):
        """Wait for zero and a stable heading after a lost reaction."""
        return self._settled is not None and now - self._settled[1] >= .2

    def update(self, frame, now):
        group = next((r for r in frame["clusters"] if r["cluster"] == self.cluster), None)
        live = set(group["matched"]) if group and group["state"] == "现场有怪" else set()
        current, choices = {}, []
        for a in frame["actors"]:
            value = a.get("alert_value")
            if (a["id"] not in live or a["candidates"] != [self.cluster] or value is None
                    or abs(frame["player_cm"][2] - a["xyz_cm"][2]) > 150):
                continue
            p = profile(self.cluster, a["monster"])
            if not p or not p["AlertRange"]:
                continue
            if dist(frame["player_cm"][:2], a["xyz_cm"][:2]) > p["AlertRange"] + 50:
                continue
            key = a["id"], a["monster"]
            old, seen, changed = self.previous.get(key, (0., now, now))
            if now - seen > 1.5:
                old, changed = 0., now
                if self._declining == key:
                    self.clear_decline()
            if value < old:
                changed = float("-inf")
                if self.last and self.last[0] == a["id"]:
                    self._declining = key
            elif value > old:
                changed = now
            current[key] = value, now, changed
            if self._declining == key:
                # 11420316 turned 46 degrees as its alert returned to zero.
                # Waiting for the turn avoids planning against a stale yaw.
                yaw = a.get("yaw_deg")
                if value != 0 or yaw is None:
                    self._settled = None
                elif self._settled is None or abs(signed(yaw - self._settled[0])) > 5:
                    self._settled = yaw, now
            if value <= 0 or value < old:
                continue
            # 100 is a high-water hint from the guard run, not a required
            # maximum. A frozen signal cannot hold the walker indefinitely.
            high = value >= 100
            if now - changed <= (3.0 if high else .35):
                choices.append((value, a["id"], "high" if high else "rising"))
        self.previous = current
        value, actor, phase = max(choices, default=(None, None, "resume"))
        if actor is not None or self._declining not in current:
            self.clear_decline()
        if self.last != (actor, phase):
            if self.emit and (self.last is not None or actor is not None):
                self.emit(dict(stage="hunt_alert", cluster=self.cluster, actor=actor,
                               phase=phase, value=value))
            self.last = actor, phase
        return actor is not None


@lru_cache(maxsize=1)
def _index():
    return json.loads(INDEX.read_text("utf8"))


def profile(cluster, monster):
    """Same combat ID may use different patrol types in different clusters."""
    data = _index()
    pair = data["groups"].get(str(cluster), {}).get(str(monster))
    if pair is None:
        return None
    patrol, action = pair
    return dict(data["profiles"][str(patrol)], patrol_type=patrol, behavior=action)


def facing(frame, target):
    actor = next((a for a in frame["actors"] if a["id"] == target.actor
                  and a["monster"] == target.monster and a["candidates"] == [target.cluster]), None)
    if actor is None or actor.get("yaw_deg") is None:
        return None
    p = profile(target.cluster, target.monster)
    if p is None or min(p["AlertRange"], p["AlertAngle"]) <= 0:
        return None
    return dict(actor, profile=p)


def bearing(src, dst):
    return degrees(atan2(dst[1] - src[1], dst[0] - src[0]))


def signed(angle):
    return (angle + 180) % 360 - 180


def geometry(actor, player):
    p, origin = actor["profile"], actor["xyz_cm"]
    gap = dist(origin[:2], player[:2])
    angle = signed(bearing(origin, player) - actor["yaw_deg"])
    half = p["AlertAngle"] / 2
    dz = abs(origin[2] - player[2])
    # The observed table uses zero height on ordinary patrols. Use a
    # same-floor guard, not a zero-height cone or unlimited vertical range.
    in_sector = (0 < gap <= p["AlertRange"] and dz <= 120
                 and (half >= 180 or abs(angle) <= half))
    return dict(distance_cm=gap, angle_deg=angle, height_gap_cm=dz, in_sector=in_sector)


def ready(actor, player):
    p = actor["profile"]
    g = geometry(actor, player)
    return g["in_sector"] and g["distance_cm"] <= min(p["BattleRange"] or 225, 225)


def valid_goal(actor, feet):
    center = (*feet[:2], feet[2] + 96)
    g = geometry(actor, center)
    p = actor["profile"]
    # Leave a margin near the edge to absorb stopping and sampling error.
    return (g["in_sector"] and g["height_gap_cm"] <= 85
            and 85 <= g["distance_cm"] <= min(p["BattleRange"] or 225, 210)
            and (p["AlertAngle"] >= 360 or abs(g["angle_deg"]) <= p["AlertAngle"] * .4))


def plan(nav, origin, actor, check, *, retry=0, others=()):
    """Return a projected facing-relative goal, never treating a preview as aggro."""
    src, p = actor["xyz_cm"], actor["profile"]
    angle = actor["yaw_deg"]
    if p["AlertAngle"] >= 360:
        angle = bearing(src, origin)
    cap = min(p["BattleRange"] or 225, p["AlertRange"], 225)
    if cap < 100:
        return None
    radius = min(185, cap * .8)
    spread = min(50, p["AlertAngle"] * .32)
    offsets = [0, 0.5, -0.5, 1, -1]
    if retry:
        offsets = [[1, .5], [-1, -.5], [0, -.5, .5]][min(2, retry - 1)]
    else:
        azimuth = signed(bearing(src, origin) - angle)
        # From the rear, aim for the nearer side *inside* the viewing cone.
        # Going straight to its centre would cross the enemy's capsule.
        if abs(azimuth) > p["AlertAngle"] / 2:
            offsets = [1, .5, 0, -.5, -1]
        if azimuth < 0:
            offsets = [-x for x in offsets]
    candidates = [(mult, (radius, max(95, radius * .8))) for mult in offsets]
    # The first arc can be blocked by a second member (11420316). A
    # shorter, central stance keeps the clearance checks intact.
    if retry and radius > 130:
        candidates.append((0, (130,)))
    for mult, radii in candidates:
        theta = radians(angle + mult * spread)
        for r in radii:
            check()
            raw = (src[0] + r * cos(theta), src[1] + r * sin(theta), src[2] - 96)
            hit = nav.locate(raw)
            if hit["status"] != "ok":
                continue
            goal = tuple(hit["feet_cm"])
            if (dist(raw[:2], goal[:2]) > 30 or not valid_goal(actor, goal)
                    or retry and dist(goal[:2], origin[:2]) < 95):
                continue
            if any(other["id"] != actor["id"] and abs(other["xyz_cm"][2] - goal[2] - 96) < 120
                   and dist(other["xyz_cm"][:2], goal[:2]) < 110 for other in others):
                continue
            # Reject gaps in the short approach. A ground test doesn't
            # establish line of sight; the game still decides alert and combat.
            middle = nav.locate(tuple((x+y)/2 for x,y in zip(goal, (*src[:2], src[2]-96))))
            if middle["status"] != "ok" or abs(middle["feet_cm"][2] - goal[2]) > 65:
                continue
            route = nav.preview(origin, goal, capabilities=[], route_style="short")
            if (route["status"] == "ok" and not route.get("links")
                    and (not retry or route.get("estimated_seconds", 99) <= 7)):
                return goal
    return None
