"""Immutable ground routes. The caller owns clearance and route validity."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import atan2, degrees, dist, hypot
from typing import Sequence

from .ground_pilot import GROUND_ARRIVAL_Z_CM, GroundGoal

Point = tuple[float, float, float]


@dataclass(frozen=True)
class GroundPath:
    """Ordered vertices of a ground polyline, in world feet cm.

    Only the endpoint is a destination for the PC route policy. The legacy
    eight-way controller also uses pass_radius_cm at intermediate vertices.
    """

    points_cm: Sequence[Point]
    revision: int = 0
    radius_cm: float = 35.0
    tolerance_z_cm: float = GROUND_ARRIVAL_Z_CM
    pass_radius_cm: float = 60.0
    corridor_cm: float = 120.0
    allow_grade: bool = False
    aim_xyz_cm: Point | None = None
    end_yaw: float | None = None
    end_pitch: float | None = None
    # One uniformly sampled Z profile per planned segment. The first and
    # last samples coincide with the segment endpoints. No extra XY vertices.
    heights_cm: tuple[tuple[float, ...], ...] = ()
    # A planner includes the origin even when no Z profile was requested.
    # On handover the character may already be past this position.
    includes_start: bool = False
    # A calibrated mesh can admit a taller step than a device's arrival band.
    # Uncalibrated routes retain their old checks.
    walk_step_cm: float | None = None

    def __post_init__(self):
        if self.walk_step_cm is not None and (
            not self.allow_grade or type(self.walk_step_cm) not in (float, int) or not 0 < self.walk_step_cm <= 45
        ):
            raise ValueError("Invalid walking step limit")
        if type(self.allow_grade) is not bool or type(self.includes_start) is not bool:
            raise ValueError("Expected boolean grade and route origin options")
        for angle, limit in ((self.end_yaw, 180), (self.end_pitch, 90)):
            if angle is not None and (type(angle) not in (int, float) or not -limit <= angle <= limit):
                raise ValueError("Invalid terminal camera angle")
        if self.aim_xyz_cm is not None:
            if self.end_yaw is not None or self.end_pitch is not None:
                raise ValueError("Choose a look point or absolute camera angles")
            object.__setattr__(self, "aim_xyz_cm", GroundGoal(self.aim_xyz_cm).feet_cm)
        if not isinstance(self.points_cm, (tuple, list)) or not 1 <= len(self.points_cm) <= 2048:
            raise ValueError("Expected 1–2048 absolute XYZ points")
        if (
            any(
                type(v) not in (int, float) or not 0 < v <= 1000
                for v in (self.pass_radius_cm, self.corridor_cm)
            )
            or self.pass_radius_cm > self.corridor_cm
        ):
            raise ValueError("The pass radius must fit inside the path corridor")
        points = []
        for item in self.points_cm:
            p = GroundGoal(item, self.revision, self.radius_cm, self.tolerance_z_cm).feet_cm
            if self.radius_cm > self.corridor_cm:
                raise ValueError("The arrival radius must fit inside the path corridor")
            if points and p == points[-1]:
                continue
            if points and p[:2] == points[-1][:2]:
                raise ValueError("Vertical connections require a separate movement action")
            points.append(p)
        if self.allow_grade:
            for a, b in zip(points, points[1:]):
                self.check_grade(a, b)
        elif max(p[2] for p in points) - min(p[2] for p in points) > self.tolerance_z_cm:
            raise ValueError("Only confirmed, level walking segments are supported")
        if not isinstance(self.heights_cm, tuple):
            raise ValueError("Expected immutable height profiles")
        if self.heights_cm:
            object.__setattr__(self, "includes_start", True)
            if not self.allow_grade or len(self.heights_cm) != len(points) - 1:
                raise ValueError("Height profiles must match the planned segments")
            station = 0.
            recent = [(station, points[0][2])]
            for heights, a, b in zip(self.heights_cm, points[:-1], points[1:], strict=True):
                if (
                    not isinstance(heights, tuple)
                    or len(heights) < 2
                    or any(type(z) not in (float, int) or not -1e9 < z < 1e9 for z in heights)
                    or heights[0] != a[2]
                    or heights[-1] != b[2]
                ):
                    raise ValueError("Invalid segment height observations")
                spacing = dist(a[:2], b[:2]) / (len(heights) - 1)
                if any(abs(x - y) > max(spacing, self._rise_limit) for x, y in zip(heights, heights[1:])):
                    raise ValueError("Non-walking vertical connection in height profile")
                if self.walk_step_cm is not None:
                    # Preserve the limit across two close samples or a segment boundary.
                    for z in heights[1:]:
                        station += spacing
                        recent = [(d, h) for d, h in recent if station-d <= self._rise_limit]
                        if any(abs(z-h) > self._rise_limit for _, h in recent):
                            raise ValueError("Non-walking vertical connection in height profile")
                        recent.append((station, z))
        object.__setattr__(self, "points_cm", tuple(points))

    @property
    def _rise_limit(self):
        # Allow 0.1 mm for Detour float roundoff on the measured PC mesh.
        return self.tolerance_z_cm if self.walk_step_cm is None else self.walk_step_cm + .01

    def check_grade(self, a, b):
        # Graded routes still require prior walkability checks by the planner.
        if abs(a[2] - b[2]) > max(dist(a[:2], b[:2]), self._rise_limit):
            raise ValueError("Non-walking vertical connection")

    @property
    def has_aim(self):
        return self.aim_xyz_cm is not None or self.end_yaw is not None or self.end_pitch is not None

    @classmethod
    def from_navigation(
        cls,
        route,
        *,
        map_version,
        mesh_revision,
        pass_radius_cm=60,
        corridor_cm=120,
        allow_grade=False,
        planner=None,
        aim_xyz_cm=None,
        end_yaw=None,
        end_pitch=None,
    ):
        """Convert an already checked, unobstructed walk. Never execute a special link."""
        return cls._walk_segment(route, arrival="settled", map_version=map_version,
                                 mesh_revision=mesh_revision, pass_radius_cm=pass_radius_cm,
                                 corridor_cm=corridor_cm, allow_grade=allow_grade, planner=planner,
                                 aim_xyz_cm=aim_xyz_cm, end_yaw=end_yaw, end_pitch=end_pitch)

    @classmethod
    def from_trigger_walk(cls, route, *, map_version, mesh_revision, planner):
        """An isolated approach ends at a device handoff, not a trip completion."""
        return cls._walk_segment(route, arrival="trigger", map_version=map_version,
                                 mesh_revision=mesh_revision, allow_grade=True, planner=planner)

    @classmethod
    def _walk_segment(cls, route, *, arrival, map_version, mesh_revision, allow_grade,
                      planner, pass_radius_cm=60, corridor_cm=120, aim_xyz_cm=None,
                      end_yaw=None, end_pitch=None):
        if (
            not isinstance(route, dict)
            or route.get("status") != "ok"
            or route.get("compact")
            or route.get("map_id") != "SP_OW_Main"
            or not map_version
            or route.get("map_version") != map_version
            or not mesh_revision
            or route.get("mesh_revision") != mesh_revision
        ):
            raise ValueError("Expected a full route for the current map and mesh version")
        parts = route.get("segments")
        if (
            not isinstance(parts, list)
            or len(parts) != 1
            or not isinstance(parts[0], dict)
            or parts[0].get("kind") != "walk"
        ):
            raise ValueError("Expected exactly one continuous walk")
        part = parts[0]
        end = part.get("end")
        if (
            not isinstance(end, dict)
            or end.get("arrival") != arrival
            or end.get("require_grounded") is not True
        ):
            raise ValueError(f"Expected a grounded {arrival} destination")
        path = cls(
            part.get("corners_cm"),
            route.get("route_revision"),
            end.get("radius_xy_cm"),
            end.get("tolerance_z_cm"),
            pass_radius_cm,
            corridor_cm,
            allow_grade=allow_grade,
            aim_xyz_cm=aim_xyz_cm,
            end_yaw=end_yaw,
            end_pitch=end_pitch,
            includes_start=True,
            walk_step_cm=route.get("walk_step_cm") if allow_grade else None,
        )
        last = GroundGoal(end.get("feet_cm")).feet_cm
        if dist(last, path.points_cm[-1]) > 0.5:
            raise ValueError("Walk corners disagree with the declared endpoint")
        path = replace(path, points_cm=(*path.points_cm[:-1], last))
        if planner is not None:
            if not allow_grade:
                raise ValueError("Mesh heights require an explicitly approved graded walk")
            from .route_height import sample_heights

            path = replace(path, heights_cm=sample_heights(planner, route, path.points_cm))
        return path


@dataclass(frozen=True)
class Leg:
    start: Point
    target: Point
    length: float
    axis: tuple[float, float]
    heading: float
    heights_cm: tuple[float, ...] = ()

    @classmethod
    def between(cls, a, b, heights_cm=()):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = hypot(dx, dy)
        axis = (dx / length, dy / length) if length else (1.0, 0.0)
        return cls(a, b, length, axis, degrees(atan2(dy, dx)), heights_cm)

    def project(self, p):
        """Remaining signed length, lateral error and distance to this finite segment."""
        f, r = self.axis
        x, y = p[0] - self.start[0], p[1] - self.start[1]
        along = x * f + y * r
        side = y * f - x * r
        return self.length - along, side, hypot(side, max(-along, along - self.length, 0.0))

    def height_at(self, remaining):
        t = max(0.0, min(1.0, remaining / self.length)) if self.length else 0.0
        if self.heights_cm:
            z = self.heights_cm
            offset = (1.0 - t) * (len(z) - 1)
            i = min(int(offset), len(z) - 2)
            return z[i] + (offset - i) * (z[i + 1] - z[i])
        return self.target[2] + t * (self.start[2] - self.target[2])


def wrap(angle):
    return (angle + 180.0) % 360.0 - 180.0


def geometry(path, start):
    points = (tuple(start), *path.points_cm)
    legs = [
        Leg.between(a, b, path.heights_cm[i - 1] if i and path.heights_cm else ())
        for i, (a, b) in enumerate(zip(points, points[1:]))
    ]
    # Count the remaining straight distance beyond each gate. Use the
    # heading span of the entire group, not just adjacent turns on an arc.
    straight = [0.0] * len(legs)
    reference = legs[-1].heading
    lo = hi = 0.0
    for i in range(len(legs) - 2, -1, -1):
        delta = wrap(legs[i].heading - reference)
        if max(hi, delta) - min(lo, delta) > 12:
            reference = legs[i].heading
            lo = hi = 0.0
        else:
            lo, hi = min(lo, delta), max(hi, delta)
            straight[i] = legs[i + 1].length + straight[i + 1]
    return legs, straight
