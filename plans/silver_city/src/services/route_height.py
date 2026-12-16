"""Resolve a route's vertical profile once, outside the control callback."""

from math import ceil, dist

from .ground_pilot import GroundGoal

SPACING_CM = 25.0


def sample_heights(planner, route, points):
    """Sample only the approved walk, preserving its ordered XY geometry."""
    identity = ("map_id", "map_version", "mesh_revision")
    if any(planner.info.get(k) != route[k] for k in identity):
        raise ValueError("Height source does not match the route mesh")
    part = route["segments"][0]
    corridor = part.get("corridor")
    start = route.get("start") or {}
    if (
        not isinstance(corridor, list)
        or not corridor
        or not all(type(ref) is int for ref in corridor)
        or start.get("surface") != corridor[0]
        or part["end"].get("surface") != corridor[-1]
        or dist(GroundGoal(start.get("feet_cm")).feet_cm, points[0]) > 0.5
    ):
        raise ValueError("Expected a complete walking corridor with its planning origin")
    allowed = set(corridor)

    def profile(a, b, n, refine):
        samples = [a[2]]
        for i in range(1, n + 1):
            x = a[0] + (b[0] - a[0]) * i / n
            y = a[1] + (b[1] - a[1]) * i / n
            # Follow the previous sample's layer. Never accept a distant floor
            # or project a point through a hole onto the nearest edge.
            hit = planner.locate([x, y, samples[-1]], snap_xy_cm=0.5, snap_z_cm=SPACING_CM)
            if refine and hit.get("status") == "outside_coverage":
                # Revisit the same positions via intermediate samples. A
                # genuine hole, unlike a steep detail triangle, still fails.
                return profile(a, b, 2 * n, False)
            if (
                hit.get("status") != "ok"
                or hit.get("surface") not in allowed
                or any(hit.get(k) != route[k] for k in (*identity, "route_revision"))
            ):
                raise ValueError("Missing, ambiguous or stale ground in the planned corridor")
            p = GroundGoal(hit.get("feet_cm")).feet_cm
            if dist(p[:2], (x, y)) > 0.5 or i == n and abs(p[2] - b[2]) > 0.5:
                raise ValueError("Ground projection disagrees with planned coordinates")
            samples.append(p[2] if i < n else b[2])
        return tuple(samples)

    return tuple(
        profile(a, b, ceil(dist(a[:2], b[:2]) / SPACING_CM), True) for a, b in zip(points, points[1:])
    )
