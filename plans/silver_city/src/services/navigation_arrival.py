"""Ground-only arrival checks and a bounded second approach from a real standstill."""
from __future__ import annotations

from dataclasses import replace
from math import ceil, dist, isfinite

from .device_navigation import feet, in_zone
from .fixed_walker import WALK_COAST_SECONDS
from .ground_path import Leg
from .interaction_landing import _xyz
from .pc_gaits import SPEED, STOP, WALK, change
from .route_height import SPACING_CM


def _short_link(nav, revision, actual, end, tolerance):
    """Check a short chord back to the active corridor, including its floor."""
    check = getattr(nav, "local_walk", None)
    if not callable(check):
        return None
    n = max(2, ceil(dist(actual[:2], end[:2])/SPACING_CM))
    trace = [a+(b-a)*i/n for i in range(1, n+1) for a, b in zip(actual, end)]
    reply = check(revision, actual, [trace])
    heights = reply.get("heights_cm") or ()
    if (reply.get("status") == "ok" and reply.get("route_revision") == revision
            and reply.get("index") == 0 and len(heights) == n
            and all(type(z) in (int, float) and isfinite(z) and abs(z-h) <= tolerance
                    for z, h in zip(heights, trace[2::3]))):
        return heights
    return None


def _short_walk(nav, path, actual, end):
    heights = _short_link(nav, path.revision, actual, end, path.tolerance_z_cm)
    if heights is None:
        return None
    try:
        return replace(path, points_cm=(actual, end), includes_start=True, allow_grade=True,
                       heights_cm=((actual[2], *heights[:-1], end[2]),))
    except ValueError:
        return None


def overrun_path(nav, path, report, actual):
    """A measured passage followed by a short coast past the last segment."""
    end = path.points_cm[-1]
    if (not report or report.get("path_ok") is not True or report.get("stationary") is not True
            or report.get("released") is not True or report.get("route_revision") != path.revision
            or len(path.points_cm) < 2 or not _xyz(actual)
            or not path.radius_cm < dist(actual[:2], end[:2]) <= min(110., path.corridor_cm)
            or abs(actual[2]-end[2]) > path.tolerance_z_cm):
        return None
    stop = (report.get("after") or {}).get("feet_xyz_cm")
    left, side, _ = Leg.between(*path.points_cm[-2:]).project(actual)
    if not _xyz(stop) or dist(actual, stop) > 10 or left >= 0 or abs(side) > path.radius_cm:
        return None
    return _short_walk(nav, path, actual, end)


def walk_back(trip, path, back):
    """Make one walking correction, allowing for a full start animation."""
    here, goal = back.points_cm
    if dist(here[:2], goal[:2]) < change(STOP, WALK).room:
        # The first part of a pivot is acceleration, not braking distance.
        # Leave an additional measured glide on already traversed ground.
        room = change(STOP, WALK, pivot=True).room + SPEED[WALK]*WALK_COAST_SECONDS
        turn = next(_setbacks(path.points_cm, (room,), path.heights_cm), None)
        if turn is None:
            return None
        space = _short_walk(trip.nav, path, here, turn)
        if space is None:
            return None
        trip.check_keys()
        trip.emit("walk_back_setup", feet_cm=here, turn_cm=turn)
        trip.walk(space)
        state = trip.stand()
        here = feet(state)
        if dist(here[:2], turn[:2]) > path.pass_radius_cm or abs(here[2]-turn[2]) > path.tolerance_z_cm:
            return state
        back = _short_walk(trip.nav, path, here, goal)
        if back is None:
            return state
    trip.check_keys()
    trip.emit("walk_back", feet_cm=here, goal_cm=goal)
    trip.walk(back)
    return trip.stand()


def at_destination(nav, route, actual, hit):
    """The tolerance circle can straddle a mesh seam, but never a wall or another floor."""
    target = route["target"]
    if hit.get("status") != "ok" or not in_zone(actual, target):
        return False
    if hit["surface"] in route["segments"][0]["corridor"]:
        return True
    end = target["feet_cm"]
    if (not _xyz(hit.get("feet_cm"))
            or hit.get("route_revision") != route["route_revision"]
            or dist(actual[:2], hit["feet_cm"][:2]) > 1
            or abs(actual[2]-hit["feet_cm"][2]) > target["tolerance_z_cm"]
            or dist(actual[:2], end[:2]) > 35):
        return False
    return _short_link(nav, route["route_revision"], actual, end, target["tolerance_z_cm"]) is not None


def _setbacks(points, distances=(420., 600., 780.), profiles=()):
    """Find approach positions at increasing distances back along the same walk."""
    total = 0.
    for i in range(len(points)-2, -1, -1):
        a, b = points[i+1], points[i]
        length = dist(a[:2], b[:2])
        if length < 1:
            continue
        for wanted in distances:
            if total < wanted <= total+length:
                f = (wanted-total)/length
                point = [x+(y-x)*f for x, y in zip(a, b)]
                if profiles:
                    point[2] = Leg.between(b, a, profiles[i]).height_at(wanted-total)
                yield point
        total += length
        if total >= distances[-1]:
            break


def second_approach(trip, route, state):
    """Plan enough room for one normal stop instead of pulsing a sub-stride distance."""
    here = feet(state)
    nav = trip.nav
    segment = route["segments"][0]
    end = route["target"]["feet_cm"]
    if (not trip.timed or not trip.local_avoidance or trip.submitted or trip.options["capabilities"]
            or len(route["segments"]) != 1 or abs(here[2]-end[2]) > 35
            or not 35 < dist(here[:2], end[:2]) <= 110):
        return None
    for point in _setbacks(segment["corners_cm"]):
        trip.check()
        hit = nav.locate(point, snap_xy_cm=.5, snap_z_cm=60)
        if (hit.get("status") != "ok" or hit["surface"] not in segment["corridor"]
                or not 300 <= dist(here[:2], hit["feet_cm"][:2]) <= 900):
            continue
        candidate = nav.plan(here, hit["feet_cm"], grounded=True, capabilities=[], max_transfers=0,
                             **trip._heading(state))
        if candidate["status"] != "ok" or len(candidate["segments"]) != 1:
            continue
        walk = candidate["segments"][0]
        if walk["kind"] == "walk" and walk["length_cm"] <= 950:
            return candidate
    return None
