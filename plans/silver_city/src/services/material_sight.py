"""Select unobstructed grab approaches from the PC map *before* routing.

Walking polygons have no walls above the floor. Use the source collision
triangles for sight, including the near side of railings and raised planters.
All public coordinates are Unreal world centimetres.
"""
import hashlib
import json
from math import dist, hypot

import numpy as np

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .material_grab import MAX_RANGE_CM, aim_point
from .navigation_planner import _PC_DATA as _COLLISION_ROOT


# Recast input shared by the original PC v7, its hook supplements, and the
# finer bake with the same collision source. Do not guess from version alone.
def _source(nav):
    identity = ("map_id", "map_version", "mesh_revision")
    for root in dict.fromkeys([nav._data, _COLLISION_ROOT]):
        stage = root / ".work/recast"
        if not (stage / "geometry-info.json").is_file():
            continue
        index = json.loads((root / "navigation-index.json").read_bytes())
        build = json.loads((root / "walk-main-build.json").read_bytes())
        meta = json.loads((stage / "geometry-info.json").read_bytes())
        if meta != build["geometry"] or meta["triangles"] != index["collision_triangles"]:
            raise ValueError("Collision source mismatch")
        if all(index[k] == nav.info[k] for k in identity):
            return stage, meta
        path = nav._data / "walk-main-build.json"
        if not path.is_file():
            continue
        derived = json.loads(path.read_bytes())
        inputs = derived.get("inputs", {})
        parent = inputs.get("geometry_source", {})
        if (parent.get("parent_mesh_revision") != index["mesh_revision"]
                or not all(parent.get(k) == index[k] == nav.info[k] for k in identity[:2])
                or derived["geometry"] != meta):
            continue
        for name, key in [("geometry-info.json", "geometry_sha256"), ("positions.f32", "positions_sha256"),
                          ("triangle-indices.u32", "triangles_sha256")]:
            with (stage / name).open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != inputs[key]:
                    raise ValueError("Unverified collision input for derived map")
        return stage, meta
    raise ValueError("No matching collision source")


class Scene:
    """One spatial index per run. Broad-phase boxes only reject, never certify hits."""
    BLOCK = 128

    @classmethod
    def open(cls, nav, check):
        try:
            check()
            stage, meta = _source(nav)
            points = np.memmap(stage / "positions.f32", mode="r", dtype="<f4")
            faces = np.memmap(stage / "triangle-indices.u32", mode="r", dtype="<u4")
            parts = np.memmap(stage / "solid-ranges.u32", mode="r", dtype="<u4")
            if hashlib.sha256(parts).hexdigest() != meta["solid_ranges_hash"]:
                raise ValueError("Unexpected convex parts")
            return cls(points.reshape(meta["vertices"], 3), faces.reshape(meta["triangles"], 3),
                       parts.reshape(meta["convex_parts"], 2), check)
        except (OSError, ValueError, IndexError, TypeError, KeyError) as exc:
            raise TargetRuntimeError("material_collision", "没有匹配的三维碰撞数据，无法预选采集站位。") from exc

    def __init__(self, vertices, faces, solids, check):
        self.vertices, self.faces, self.solids = vertices, faces, solids
        self.check = check
        if not len(faces) or not len(vertices) or faces.max() >= len(vertices):
            raise ValueError("Invalid sight geometry")
        if (len(solids) and (solids[-1, 1] > len(faces) or (solids[:, 1] <= solids[:, 0]).any()
                            or (solids[1:, 0] < solids[:-1, 1]).any())):
            raise ValueError("Invalid convex ranges")
        count = (len(faces)+self.BLOCK-1)//self.BLOCK
        self.low = np.empty((3, count), dtype=np.float32)
        self.high = np.empty_like(self.low)
        # A group of adjacent faces usually belongs to the same building or prop.
        # Bound each group exactly even when a triangle crosses several streets.
        for i in range(0, count, 4096):
            check()
            ids = faces[i*self.BLOCK:(i+4096)*self.BLOCK].ravel()
            starts = np.arange(0, len(ids), 3*self.BLOCK)
            for axis in range(3):
                coords = vertices[:, axis][ids]
                self.low[axis, i:i+len(starts)] = np.minimum.reduceat(coords, starts)
                self.high[axis, i:i+len(starts)] = np.maximum.reduceat(coords, starts)
        if not np.isfinite(self.low).all() or not np.isfinite(self.high).all():
            raise ValueError("Invalid sight bounds")
        self._last = None

    def target(self, point):
        if self._last is None or self._last.point != point:
            self._last = self._target(point)
        return self._last

    def _world(self, ids):
        return self.vertices[self.faces[ids]][:, :, [0, 2, 1]] * [100., -100., 100.]

    def _allowances(self, point, ids, near):
        # Some anchors sit inside a collision box. Only that exact convex
        # part can have a terminal allowance. Never ignore another object in
        # front of it, including a railing just centimetres from the target.
        allowance = np.zeros(len(ids), dtype=float)
        for i in np.unique(np.searchsorted(self.solids[:, 1], ids[near], side="right")):
            if i >= len(self.solids):
                continue
            start, end = self.solids[i]
            first = np.searchsorted(ids, start)
            if first == len(ids) or ids[first] >= end:
                continue
            vertices = self._world(slice(start, end)) - aim_point(point)
            if (vertices.min((0, 1)) > .3).any() or (vertices.max((0, 1)) < -.3).any():
                continue
            a, b, c = vertices.transpose(1, 0, 2)
            normals = np.cross(b-a, c-a)
            inside = np.einsum("ij,ij->i", normals, vertices.mean((0, 1))-a)
            offset = np.einsum("ij,ij->i", normals, -a)
            size = np.linalg.norm(normals, axis=1)
            valid = (size > 1e-6) & (np.abs(inside) > 1e-6)
            if valid.sum() < 4:
                continue
            depth = np.sign(inside[valid])*offset[valid]/size[valid]
            nearest = float(depth.min())
            if nearest < -.3:
                continue
            # Approach an attachment from its exposed side. An oblique
            # view up to about 30 degrees from the nearest face normal can
            # intersect slightly deeper, but not through the back of a wall.
            limit = min(55., 2.+1.15*max(0., nearest))
            # Four observed chimney grabs enter the same enclosing part
            # 47–112 cm before the sand anchor, including a view from below.
            if point.item == 41030002:
                limit = 125.
            allowance[first:np.searchsorted(ids, end)] = limit
        return allowance

    def _target(self, point):
        self.check()
        x, y, z = point.xyz
        radius = (MAX_RANGE_CM+300) / 100
        mask = np.ones(self.low.shape[1], dtype=bool)
        for i, c in enumerate((x/100, z/100, -y/100)):
            mask &= (self.low[i] <= c+radius) & (self.high[i] >= c-radius)
        selected = np.flatnonzero(mask)[:, None]*self.BLOCK + np.arange(self.BLOCK)
        ids = selected[selected < len(self.faces)]
        xyz = self._world(ids)
        low, high = xyz.min(1)-point.xyz, xyz.max(1)-point.xyz
        keep = ((low <= 100*radius) & (high >= -100*radius)).all(1)
        near = ((low[keep] <= 125) & (high[keep] >= -125)).all(1)
        return Sight(point, xyz[keep], self._allowances(point, ids[keep], near))


class Sight:
    """Two-sided segment/triangle intersections from one material to many stances."""

    def __init__(self, point, triangles, allowance=None):
        self.point = point
        self.aim = np.array(aim_point(point), float)
        a, b, c = (np.asarray(triangles, float).reshape(-1, 3, 3) - self.aim).transpose(1, 0, 2)
        # With one common endpoint the three barycentric numerators are linear
        # in the view vector. Cache them once, independent of facing or winding.
        edges = np.stack([np.cross(b, c), np.cross(c, a), np.cross(a, b)], axis=1)
        volume = np.einsum("ij,ij->i", a, edges[:, 0])
        valid = np.abs(volume) > 1e-7
        self.edges = edges[valid] / volume[valid, None, None]
        self.allowance = allowance[valid] if allowance is not None else np.zeros(len(self.edges))

    def _view(self, origin):
        vec = origin - self.aim
        length = float(np.linalg.norm(vec))
        if not self.edges.size or not 0 < length <= MAX_RANGE_CM+300:
            return 0
        w = np.einsum("ijk,k->ij", self.edges, vec)
        # For a hit the inverse segment fraction is the sum of the three
        # coefficients. Ignore the terminal pickup volume, never a wall before it.
        s = w[:, 0] + w[:, 1] + w[:, 2]
        hits = (w[:, 0] >= -1e-8) & (w[:, 1] >= -1e-8) & (w[:, 2] >= -1e-8) & (s >= 1)
        if not hits.any():
            return 2
        depth = length/s[hits]
        if (depth > self.allowance[hits]).any():
            return 0
        # Prefer looking down onto a ledge over aiming up through its lip.
        return 1 if (depth > 2).any() else 2

    def grade(self, feet, height=192.):
        """Zero rejects. Prefer room for the shoulder camera and stop drift."""
        x, y, z = feet
        dx, dy = self.aim[0]-x, self.aim[1]-y
        r = hypot(dx, dy)
        if r < 80 or dist((x, y, z+height/2), self.point.xyz) > MAX_RANGE_CM:
            return 0
        # Focus camera is right of the character. Project to the shoulder
        # plane, so a wall *behind* the feet cannot be mistaken for cover.
        ux, uy = dx/r, dy/r

        def view(side, offset):
            return self._view((x-uy*side, y+ux*side, z+height/2+offset))

        center = view(0, 40)
        if not center:
            return 0
        main = min(center, view(55, 40))
        if not main:
            return 0
        return main+1 if view(-25, 27) and view(80, 27) else 1
