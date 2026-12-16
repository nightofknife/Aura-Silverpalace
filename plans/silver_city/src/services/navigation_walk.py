"""Bind a complete PC navigation walk to the ground actor, outside the control loop."""

from __future__ import annotations

from dataclasses import replace
from math import dist, isfinite

from .ground_path import GroundPath, Leg
from .ground_pilot import GroundGoal


def _mix(a, b, fraction):
    return tuple(x + fraction * (y - x) for x, y in zip(a, b))


def _crossings(segment, margin):
    """Minimize the distance through the interior of the ordered Detour portals."""
    corridor, edges = segment.get("corridor"), segment.get("shared_edges")
    if not isinstance(corridor, list) or not corridor or not isinstance(edges, list) or len(edges) + 1 != len(corridor):
        raise ValueError("Expected one shared edge per adjacent pair of faces")
    portals = []
    for i, edge in enumerate(edges):
        if not isinstance(edge, dict) or (edge.get("from"), edge.get("to")) != (corridor[i], corridor[i + 1]):
            raise ValueError("Walk portal does not match the corridor")
        points = edge.get("endpoints_cm")
        if not isinstance(points, list) or len(points) != 2:
            raise ValueError("Expected two portal endpoints")
        a, b = (GroundGoal(point).feet_cm for point in points)
        length = dist(a[:2], b[:2])
        if length < 1:
            raise ValueError("Degenerate walking portal")
        # A small portal has to be approached near its midpoint. The inset
        # is measured along the edge, not a claim about obstacle clearance.
        pad = min(0.46, margin / length)
        portals.append((a, b, (b[0] - a[0]) / length, (b[1] - a[1]) / length, length, pad))

    pts = [segment["corners_cm"][0]]
    pts.extend(_mix(a, b, 0.5) for a, b, *_ in portals)
    pts.append(segment["end"]["feet_cm"])
    # Each adjacent pair lies on one convex face. Holding both neighbours
    # fixed, the minimum is the intersection with their chord, clamped to
    # the usable interval of this portal. Sweep in both directions.
    for sweep in range(56):
        order = range(len(portals))
        for i in reversed(order) if sweep % 2 else order:
            a, b, x, y, length, pad = portals[i]
            p, q = pts[i], pts[i + 2]
            px, py = p[0] - a[0], p[1] - a[1]
            qx, qy = q[0] - a[0], q[1] - a[1]
            h = max(0.01, abs(x * py - y * px))
            k = max(0.01, abs(x * qy - y * qx))
            t = ((x * px + y * py) * k + (x * qx + y * qy) * h) / ((h + k) * length)
            pts[i + 1] = _mix(a, b, max(pad, min(t, 1 - pad)))
    return pts


def _bends(points):
    """Drop intermediate crossings that are straight to within 2 mm."""
    keep = [0, len(points) - 1]
    todo = [tuple(keep)]
    while todo:
        i, j = todo.pop()
        if j <= i + 1:
            continue
        leg = Leg.between(points[i], points[j])
        deviation, k = max((leg.project(points[m])[2], m) for m in range(i + 1, j))
        if deviation > 0.2:
            keep.append(k)
            todo.extend(((i, k), (k, j)))
    return [points[k] for k in sorted(keep)]


def navigation_walk(route, *, map_version, mesh_revision, portal_inset_cm=86, pass_radius_cm=50, corridor_cm=120):
    """Convert a full, level walk. Validate the source before moving any gates."""
    path = GroundPath.from_navigation(route, map_version=map_version, mesh_revision=mesh_revision,
                                      pass_radius_cm=pass_radius_cm, corridor_cm=corridor_cm)
    if type(portal_inset_cm) not in (float, int) or not isfinite(portal_inset_cm) or not 0 <= portal_inset_cm <= 500:
        raise ValueError("Expected a portal inset of 0–500 cm")
    start = route.get("start") or {}
    target = route.get("target") or {}
    segment = route["segments"][0]
    corridor = segment.get("corridor")
    if (not isinstance(corridor, list) or not corridor or start.get("surface") != corridor[0]
            or target.get("surface") != corridor[-1] or target != segment["end"]
            or dist(GroundGoal(start.get("feet_cm")).feet_cm, path.points_cm[0]) > 0.5):
        raise ValueError("Inconsistent route start, end or surface")
    # The planning origin is an observation, never a waypoint to drive back to.
    if not portal_inset_cm or len(corridor) == 1:
        return replace(path, points_cm=path.points_cm[1:] or path.points_cm)
    points = _crossings(segment, portal_inset_cm)
    if max(p[2] for p in points) - min(p[2] for p in points) > path.tolerance_z_cm:
        raise ValueError("Walking corridor changes height")
    return replace(path, points_cm=_bends(points)[1:])
