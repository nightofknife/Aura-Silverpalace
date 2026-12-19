"""Optional map identity for a selected hook. This is not an availability signal."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re

from .interaction_landing import _xyz


def _fixed_destination(record):
    if not isinstance(record, dict) or type(record.get("hook_type")) is not int or record["hook_type"] not in range(4):
        raise ValueError("Invalid fixed hook type")
    target = record.get("configured_target_cm")
    if not _xyz(target):
        raise ValueError("Invalid fixed hook destination")
    surface, feet = record.get("expected_surface"), record.get("expected_feet_cm")
    if record.get("status") == "projected":
        if (type(surface) is not int or surface <= 0 or not _xyz(feet)
                or math.dist(feet[:2], target[:2]) > .501 or abs(feet[2]-target[2]) > 45.001):
            raise ValueError("Invalid fixed hook projection")
    elif (record.get("status") not in ("height_unresolved", "no_surface", "surface_ambiguous")
          or feet is not None or surface is not None):
        raise ValueError("Unexpected ground for an unresolved fixed hook")
    return dict(hook_type=record["hook_type"], status=record["status"], configured_target_cm=target,
                expected_surface=surface, expected_feet_cm=feet, prediction_only=True)


def _project(p, a, b):
    dx, dy, dz = b[0]-a[0], b[1]-a[1], b[2]-a[2]
    norm = dx*dx + dy*dy + dz*dz
    if norm == 0:
        return math.dist(a, p), a, 0.
    f = ((p[0]-a[0])*dx + (p[1]-a[1])*dy + (p[2]-a[2])*dz) / norm
    t = min(1., max(0., f))
    snapped = (a[0]+t*dx, a[1]+t*dy, a[2]+t*dz)
    return math.dist(p, snapped), snapped, t


class HookMap:
    """Read once outside the control loop. Never pick the closest of multiple hits."""

    # Markers are rounded to integer cm. Only allow rounding and small chord errors.
    LIMIT_CM = 2.

    def __init__(self, path: Path | str):
        data = json.loads(Path(path).read_bytes())
        if (data.get("schema") != "silver_hook_map.v1" or data.get("map_id") != "SP_OW_Main"
                or not data.get("mesh_revision") or not data.get("map_version") or not data.get("entries")):
            raise ValueError("Expected a versioned PC hook index")
        self.meta = {name: data[name] for name in ("map_id", "mesh_revision", "map_version", "source_bundle")}
        self._cells = {}
        self._paths = {}
        self._fixed = {}
        for key, entry in data["entries"].items():
            kind, points = entry["kind"], entry["points_cm"]
            if (not re.fullmatch(r"special:[0-9]+:[1-9][0-9]*", key) or kind not in ("hook", "spline_hook")
                    or not points or (kind == "hook") != (len(points) == 1) or not all(map(_xyz, points))):
                raise ValueError("Invalid hook record")
            if "fixed" in entry:
                if kind != "hook":
                    raise ValueError("A sliding hook cannot carry a fixed landing")
                self._fixed[key] = dict(_fixed_destination(entry["fixed"]), aim_xyz_cm=points[0])
            distance = 0.
            for a, b in zip(points, points[1:] or points):
                length = math.dist(a, b)
                if length > 100:
                    raise ValueError("Missing intermediate spline samples")
                for x in self._bins(a[0], b[0]):
                    for y in self._bins(a[1], b[1]):
                        self._cells.setdefault((kind, x, y), []).append((key, a, b, distance, length))
                distance += length
            if kind == "spline_hook":
                if distance <= 0:
                    raise ValueError("Zero-length hook path")
                self._paths[key] = (tuple(map(tuple, points)), distance)

    def track_points(self, match):
        """Frozen A-to-B geometry for tracking a previously identified spline."""
        if (not match or not match.get("track")
                or any(match.get(k) != v for k, v in self.meta.items())):
            return None
        path = self._paths.get(match.get("device"))
        return path[0] if path else None

    @classmethod
    def _bins(cls, a, b):
        return range(math.floor((min(a, b)-cls.LIMIT_CM)/100), math.floor((max(a, b)+cls.LIMIT_CM)/100)+1)

    def match(self, state):
        item = state.get("interaction") or {}
        raw = item.get("evidence") or {}
        point = [raw.get(k) for k in ("x", "y", "z")]
        if ((state.get("world") or {}).get("map_id") != self.meta["map_id"]
                or item.get("selection") != "selected" or item.get("id_type") != "move_point"
                or not item.get("point_id") or item["point_id"] != item.get("selected_id") or not _xyz(point)):
            return None
        cell = item.get("kind"), math.floor(point[0]/100), math.floor(point[1]/100)
        found = {}
        for key, a, b, offset, length in self._cells.get(cell, ()):
            error, projected, fraction = _project(point, a, b)
            if error <= self.LIMIT_CM:
                found.setdefault(key, []).append((error, offset + fraction * length, projected))
        if len(found) != 1:
            return None
        (key, hits), = found.items()
        error, station, xyz = min(hits, key=lambda hit: hit[0])
        result = dict(**self.meta, source="offline_geometry", device=key,
                      setup_id=int(key.split(":")[-1]), marker_error_cm=round(error, 3),
                      marker_cm=point)
        if key in self._fixed:
            result["fixed"] = deepcopy(self._fixed[key])
        if key in self._paths:
            # A and B are the exported order only. A hook can attach in the
            # middle. At a self-crossing identity can be known but arc length not.
            points, total = self._paths[key]
            ambiguous = max(abs(u-station) for _, u, _ in hits) > 2*self.LIMIT_CM
            result["track"] = dict(
                a_cm=list(points[0]), b_cm=list(points[-1]), length_cm=round(total, 3),
                attach_cm=None if ambiguous else [round(v, 3) for v in xyz],
                from_a_cm=None if ambiguous else round(station, 3),
                from_b_cm=None if ambiguous else round(total-station, 3),
                fraction=None if ambiguous else round(station/total, 6),
                travel_direction=None,
            )
        return result
