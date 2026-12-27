"""Select distinct, supported standing positions around locked main-world pins."""
from __future__ import annotations

from math import atan2, cos, dist, isfinite, pi, sin

from . import stair_landing
from .fast_travel import FastTravelOptions
from .interaction_landing import _xyz


def nearby(xyz, marker, *, approaching=False):
    # Do not strand a still-locked pin at the outside of the verification
    # radius. All three field activations were checked within 132 cm.
    radius, height = (140, 60) if approaching else (250, 80)
    return dist(xyz[:2], marker[:2]) <= radius and abs(xyz[2] - marker[2]) <= height


def at_stage(xyz, stage):
    return dist(xyz[:2], stage[:2]) <= 35 and abs(xyz[2] - stage[2]) <= 20


def _cost(nav, anchors, goal, check, overhead_s):
    best, reason = None, "no_verified_approach"
    for anchor_id, start in anchors:
        check()
        overhead = overhead_s if anchor_id else 0.
        if best and dist(start[:2], goal[:2]) / 701 + overhead > best["estimate_s"]:
            continue
        if anchor_id is None and at_stage(start, goal):
            return dict(estimate_s=0., anchor_id=None), None
        route = nav.preview(start, goal, grounded=True, capabilities=[], route_style="short")
        seconds = route.get("estimated_seconds")
        if (route["status"] != "ok" or route.get("preview") is not True or route.get("links")
                or type(seconds) not in (float, int) or not isfinite(seconds) or seconds < 0):
            reason = route.get("reason") or reason
            continue
        if not best or seconds + overhead < best["estimate_s"]:
            best = dict(estimate_s=round(seconds + overhead, 3), anchor_id=anchor_id)
    return best, reason


def stances(nav, marker, origin):
    """Keep the near side first. Neither a map icon nor a spawn is a standing point."""
    x, y, z = marker
    start = round(atan2(origin[1]-y, origin[0]-x) * 12/pi)
    for radius in (130, 95, 175):
        for step in range(24):
            angle = (start + (step+1)//2 * (-1 if step % 2 else 1)) * pi/12
            xy = (x + radius*cos(angle), y + radius*sin(angle))
            column = nav.surfaces([*xy, z], snap_z_cm=100)
            if column.get("status") != "ok":
                continue
            floors = column["candidates"]
            if not floors or any(abs(f["feet_cm"][2] - floors[0]["feet_cm"][2]) > 5 for f in floors):
                continue
            hit = floors[0]
            pos = hit["feet_cm"]
            if dist(xy, pos[:2]) <= 1 and abs(pos[2]-z) <= 60:
                yield hit


def options(nav, snapshot, origin, check, excluded=()):
    """Screen connected floors cheaply. navigate still compares actual PC travel times."""
    anchors = [(None, origin)] + [
        (p["id"], p["feet_cm"]) for p in snapshot["points"]
        if p["unlocked"] is True and p["surface"] is not None and _xyz(p["feet_cm"])
        and dist(p["feet_cm"], origin) > 150
    ]
    choices, inaccessible = [], {}
    travel = FastTravelOptions()
    overhead = travel.seconds + travel.min_saving
    for pin in snapshot["points"]:
        if pin["unlocked"] is not False or pin["id"] in excluded:
            continue
        marker = pin["marker_cm"]
        priority = sorted(anchors, key=lambda item: dist(item[1], marker)/701 + (overhead if item[0] else 0))
        if nearby(origin, marker, approaching=True):
            choices.append(dict(point_id=pin["id"], marker_cm=marker, goal_cm=origin,
                                estimate_s=0., anchor_id=None, region=None))
            continue
        seen = set()
        reason = "no_standing_floor"
        for hit in stances(nav, marker, priority[0][1]):
            check()
            # A disconnected local walk region remains disconnected when
            # changing the angle of approach within that same region.
            if hit["region"] in seen:
                continue
            seen.add(hit["region"])
            best, reason = _cost(nav, priority, hit["feet_cm"], check, overhead)
            if best:
                choices.append(dict(point_id=pin["id"], marker_cm=marker, goal_cm=hit["feet_cm"],
                                    region=hit["region"], **best))
                break
        else:
            # The upper floor may need an individually surveyed stair landing.
            # This only selects a lower approach. The crossing needs live evidence.
            stairs = []
            for step in stair_landing.approaches(nav, marker):
                cost, reason = _cost(nav, priority, step["stage_cm"], check, overhead)
                if cost:
                    cost["estimate_s"] += step["seconds"]
                    stairs.append(dict(point_id=pin["id"], marker_cm=marker, **step, **cost))
            if stairs:
                choices.append(min(stairs, key=lambda c: c["estimate_s"]))
            else:
                inaccessible[pin["id"]] = dict(reason=reason, regions=sorted(seen))
    return sorted(choices, key=lambda c: (c["estimate_s"], c["point_id"])), inaccessible
