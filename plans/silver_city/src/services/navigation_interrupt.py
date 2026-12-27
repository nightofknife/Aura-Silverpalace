"""Verify a task handoff and reconnect to the active ground walk without publishing a new plan."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import replace
from itertools import accumulate
from math import ceil, dist, isfinite

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .device_navigation import controlled
from .ground_path import Leg
from .interaction_landing import _xyz
from .route_height import SPACING_CM
from .route_resume import resume_ground_path

REJOIN_CM = 600.


def verify_handoff(previous, state, *, combat=False):
    """A fresh sampler has its own sequence numbers. Only the game clock spans both reads."""
    before, now = previous["sample"], state["sample"]
    world = state.get("world") or {}
    then, clock = before.get("game_time_s"), now.get("game_time_s")
    if (now.get("source") != "live" or now.get("generation") is None
            or now["generation"] != before.get("generation") or now.get("error")
            or now.get("reset") or now.get("duplicate")
            or type(now.get("read_ms")) not in (int, float) or not 0 <= now["read_ms"] <= 150
            or any(type(t) not in (int, float) or not isfinite(t) for t in (then, clock))
            or clock < then or (not combat and clock == then)
            or world.get("map_id") != "SP_OW_Main" or world.get("in_combat") is not combat
            or any(world.get(k) != previous["world"].get(k) for k in ("map_id", "instance_id", "visit_id"))
            or not combat and not controlled(state)):
        raise TargetRuntimeError("navigation_state_lost", "Cannot verify the world across the navigation handoff.")


def _check_version(route, reply):
    if any(route.get(k) is None or reply.get(k) != route[k]
           for k in ("map_id", "map_version", "mesh_revision", "route_revision")):
        raise TargetRuntimeError("navigation_state_lost", "The active route changed during the navigation handoff.")


def checked_location(nav, route, actual):
    hit = nav.locate(actual)
    _check_version(route, hit)
    if (hit.get("status") != "ok" or not _xyz(hit.get("feet_cm")) or hit.get("surface") is None
            or dist(actual[:2], hit["feet_cm"][:2]) > 1 or abs(actual[2]-hit["feet_cm"][2]) > 45):
        raise TargetRuntimeError("navigation_state_lost", "Cannot locate the new ground position.")
    return hit


def _connector_options(suffix, actual):
    """Prefer a shallow diagonal over a perpendicular turn, up to the next original vertex."""
    a = suffix.points_cm[0]
    offset = dist(actual[:2], a[:2])
    if offset >= .5 and suffix.heights_cm:
        b = suffix.points_cm[1]
        leg = Leg.between(a, b, suffix.heights_cm[0])
        advance = min(leg.length, max(100., 2 * offset))
        lead = (a[0] + advance * leg.axis[0], a[1] + advance * leg.axis[1], leg.height_at(leg.length-advance))
        if dist(actual[:2], lead[:2]) <= REJOIN_CM:
            yield resume_ground_path(suffix, 1, lead)[0]
    yield suffix


def _trace(actual, suffix):
    join = suffix.points_cm[0]
    n = max(2, ceil(dist(actual[:2], join[:2]) / SPACING_CM))
    return [x + (y-x)*i/n for i in range(1, n+1) for x, y in zip(actual, join)]


def rejoin_walk(nav, route, path, station_cm, actual, *, local_token=None):
    """Return a checked connector plus the unchanged suffix, or None if a new plan is necessary.

    Match only around the last confirmed progress. A crossing later in the walk
    must never be mistaken for the next bend. local_walk checks the actual
    floor, walls and directed portals, including when pushed off the corridor.
    """
    hit = checked_location(nav, route, actual)
    if path.revision != route["route_revision"]:
        raise TargetRuntimeError("navigation_state_lost", "Cannot reuse a stale walk.")
    if not path.heights_cm:
        return None
    # The same six-metre local search bound as resume_ground_path. Never
    # enlarge the walking tolerance on the path delivered to the controller.
    points = path.points_cm
    stations = list(accumulate((dist(a[:2], b[:2]) for a, b in zip(points, points[1:])), initial=0.))
    index = max(1, bisect_left(stations, station_cm - .01))
    try:
        suffix, index, _ = resume_ground_path(replace(path, corridor_cm=REJOIN_CM), index, actual)
    except ValueError:
        return None
    matched = stations[index] - dist(points[index][:2], suffix.points_cm[0][:2])
    if abs(matched - station_cm) > REJOIN_CM:
        return None
    options = list(_connector_options(suffix, actual))
    traces = [_trace(actual, option) for option in options]
    kwargs = {} if local_token is None else {"local_token": local_token}
    result = nav.local_walk(path.revision, actual, traces, **kwargs)
    _check_version(route, result)
    if result.get("status") == "blocked":
        return None
    i = result.get("index")
    heights = result.get("heights_cm") or ()
    if (result.get("status") != "ok" or type(i) is not int or not 0 <= i < len(options)
            or len(heights) * 3 != len(traces[i])
            or any(type(z) not in (int, float) or not isfinite(z) for z in heights)):
        raise TargetRuntimeError("navigation_state_lost", "No current surface validation for the return path.")
    suffix = replace(options[i], corridor_cm=path.corridor_cm, revision=path.revision)
    join = suffix.points_cm[0]
    if abs(heights[-1]-join[2]) > path.tolerance_z_cm:
        return None
    if dist(actual[:2], join[:2]) < .5:
        return suffix
    # Preserve the sampled mesh profile on the new chord. The original
    # landing point remains exact at the seam with the immutable suffix.
    origin = (*actual[:2], hit["feet_cm"][2])
    connector = (origin[2], *heights[:-1], join[2])
    try:
        return replace(suffix, points_cm=(origin, *suffix.points_cm),
                       heights_cm=(connector, *suffix.heights_cm))
    except ValueError:
        return None
