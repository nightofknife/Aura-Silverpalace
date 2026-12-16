"""Rebase a preplanned walk on the observed position after a released input lease."""

from dataclasses import replace
from math import ceil

from .ground_path import GroundPath, Leg
from .ground_pilot import GroundGoal


def resume_ground_path(path: GroundPath, next_index: int, feet_cm):
    """Project onto the nearby forward line, independent of vertex radii.

    Return the suffix, original index of its first retained vertex and
    whether a projected starting sample was added. The caller verifies the
    same session, input release, stationary feet and current mesh.
    """
    p = GroundGoal(feet_cm).feet_cm
    if not path.heights_cm or type(next_index) is not int or not 1 <= next_index < len(path.points_cm):
        raise ValueError("Expected an active segment of a sampled walk")
    # The last measured segment and at most the next six metres cover the
    # brief coast after release. Never search the whole route at a crossing.
    best = None
    beyond = 0.0
    for i in range(next_index, len(path.points_cm)):
        a, b = path.points_cm[i - 1 : i + 1]
        leg = Leg.between(a, b, path.heights_cm[i - 1])
        left, _, offset = leg.project(p)
        left = max(0.0, min(leg.length, left))
        if i > next_index and beyond + leg.length - left > 600.0:
            break
        if best is None or offset < best[0]:
            best = (offset, i, leg, left)
        if i > next_index:
            beyond += leg.length
    offset, i, leg, left = best
    if offset > path.corridor_cm:
        raise ValueError("Replan from the current surface before resuming")
    points = path.points_cm[i:]
    heights = path.heights_cm[i:]
    added = left > 0.01
    if added:
        origin = (leg.target[0] - left * leg.axis[0], leg.target[1] - left * leg.axis[1], leg.height_at(left))
        count = max(1, ceil(left / leg.length * (len(leg.heights_cm) - 1)))
        first = (
            origin[2],
            *(leg.height_at(left * (1.0 - j / count)) for j in range(1, count)),
            leg.target[2],
        )
        points = (origin, *points)
        heights = (first, *heights)
    return replace(path, points_cm=points, heights_cm=heights, revision=path.revision + 1), i, added
