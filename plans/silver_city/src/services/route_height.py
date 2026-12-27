"""Resolve a route's vertical profile once, outside the control callback."""

from math import ceil, dist

from .ground_pilot import GroundGoal

SPACING_CM = 25.0


def sample_heights(planner, route, points, *, profiles=None):
    """Sample only the approved walk, preserving its ordered XY geometry."""
    identity = ("map_id", "map_version", "mesh_revision")
    if any(planner.info.get(k) != route[k] for k in identity):
        raise ValueError("Height source does not match the route mesh")
    step = route.get("walk_step_cm")
    if step is not None and step != planner.info.get("walk_step_cm"):
        raise ValueError("Step limit does not match the route mesh")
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
    if route.get("route_style") == "fastest":
        hit = planner.walk_heights(route, points, corridor)
        if hit["status"] == "discard_stale":
            raise ValueError("Stale planned ground heights")
        if hit["status"] == "ok":
            if any(hit.get(k) != route[k] for k in (*identity, "route_revision")):
                raise ValueError("Height source does not match the route mesh")
            rows = tuple(tuple(row) for row in hit["heights"])
            if profiles is not None and route.get("landing_token") is not None:
                key = (route["mesh_revision"], route["landing_token"], tuple(corridor))
                profiles.setdefault(key, {}).update(zip(zip(points, points[1:]), rows, strict=True))
            return rows

    def profile(a, b, n, refine):
        samples = [a[2]]
        limit = max(step + .01 if step is not None else part["end"].get("tolerance_z_cm", 20.),
                    dist(a[:2], b[:2])/n)
        for i in range(1, n + 1):
            x = a[0] + (b[0] - a[0]) * i / n
            y = a[1] + (b[1] - a[1]) * i / n
            # Follow the previous sample's layer. Never accept a distant floor
            # or project a point through a hole onto the nearest edge.
            hit = planner.locate([x, y, samples[-1]], snap_xy_cm=0.5, snap_z_cm=max(SPACING_CM, step + .01) if step is not None else SPACING_CM)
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
            height = p[2] if i < n else b[2]
            # A coarse interval can straddle a steep detail triangle even
            # when both projections succeeded. Measure its midpoint on this
            # corridor once. GroundPath still checks every resulting step.
            if refine and abs(height-samples[-1]) > limit:
                return profile(a, b, 2*n, False)
            samples.append(height)
        return tuple(samples)

    # One flight owns this cache. Reuse only fully identical chords on the
    # approved corridor. The first chord typically changes at real touchdown.
    cache = None
    if profiles is not None and route.get("landing_token") is not None:
        key = (route["mesh_revision"], route["landing_token"], tuple(corridor))
        cache = profiles.setdefault(key, {})
    heights = []
    for a, b in zip(points, points[1:]):
        if cache is not None and (a, b) in cache:
            heights.append(cache[a, b])
        else:
            result = profile(a, b, ceil(dist(a[:2], b[:2]) / SPACING_CM), True)
            if cache is not None:
                cache[a, b] = result
            heights.append(result)
    return tuple(heights)
