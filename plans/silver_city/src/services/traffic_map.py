"""Indexed PC traffic curves. Distances, stationing and XYZ are in centimetres.

Road lines are directed, including those authored as Backward. A movement
number is scoped to one approach, never to a whole city or a manager slot.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from math import floor, radians
from pathlib import Path

import numpy as np


DEFAULT_TRAFFIC_MAP = Path(__file__).resolve().parents[2] / "data/traffic/sp_ow_main.npz"
_CELL = 600.


@dataclass(frozen=True)
class Lane:
    key: str
    length: float
    successors: tuple[str, ...]
    movement: int | None
    turn: str | None
    xyz: np.ndarray

    @property
    def rail(self):
        return self.key.startswith("tram:")

    def sample(self, station):
        """Uniform authored distance, including rail loop wrap."""
        s = np.asarray(station)
        if self.rail:
            s = np.remainder(s, self.length)
        u = np.clip(s * ((len(self.xyz)-1) / self.length), 0., len(self.xyz)-1)
        i = np.minimum(u.astype(np.intp), len(self.xyz)-2)
        return self.xyz[i] + (u-i)[..., None] * (self.xyz[i+1] - self.xyz[i])


@dataclass(frozen=True)
class Fix:
    lane: str
    s: float
    xy: float
    dz: float
    score: float


class _SegmentGrid:
    """A static uniform grid of segment midpoints, built once, separate for rail."""

    def __init__(self, lanes):
        self.lanes = tuple(lanes)
        count = np.array([len(line.xyz)-1 for line in self.lanes])
        self.line_id = np.repeat(np.arange(len(count)), count)
        self.base = np.cumsum(count) - count
        self.p = np.vstack([line.xyz[:-1] for line in self.lanes])
        self.d = np.vstack([np.diff(line.xyz, axis=0) for line in self.lanes])
        self.norm2 = self.d[:, 0]**2 + self.d[:, 1]**2
        if self.norm2.min() <= 0:
            raise ValueError("zero horizontal traffic segment")
        self.half = float(np.sqrt(self.norm2.max()) / 2)
        cell = np.floor((self.p[:, :2] + self.d[:, :2] * .5) / _CELL).astype(np.int64)
        # Integer grid coordinates retain both signed components independently.
        codes = cell[:, 0] * 2**32 + cell[:, 1]
        order = codes.argsort(kind="stable")
        boundaries = np.r_[0, np.flatnonzero(np.diff(codes[order]))+1, len(order)]
        self.cells = {int(codes[order[i]]): order[i:j] for i, j in zip(boundaries[:-1], boundaries[1:])}

    def locate(self, position, yaw_deg, radius, vertical):
        x, y, z = position
        reach = radius + self.half
        groups = [self.cells[ix*2**32 + iy]
                  for ix in range(floor((x-reach)/_CELL), floor((x+reach)/_CELL)+1)
                  for iy in range(floor((y-reach)/_CELL), floor((y+reach)/_CELL)+1)
                  if ix*2**32 + iy in self.cells]
        if not groups:
            return ()
        indices = groups[0] if len(groups) == 1 else np.concatenate(groups)
        delta = self.d[indices]
        offset = self.p[indices] - (x, y, z)
        t = np.clip(-(offset[:, 0]*delta[:, 0] + offset[:, 1]*delta[:, 1]) / self.norm2[indices], 0., 1.)
        error = offset + delta * t[:, None]
        dist = np.hypot(error[:, 0], error[:, 1])
        dz = abs(error[:, 2])
        angle = np.arctan2(delta[:, 1], delta[:, 0]) - radians(yaw_deg)
        da = abs((angle + np.pi) % (2*np.pi) - np.pi)
        valid = np.flatnonzero((dist <= radius) & (dz <= vertical) & (da <= radians(65.)))
        found = {}
        for j in valid:
            i = indices[j]
            idx = self.line_id[i]
            lane = self.lanes[idx]
            old = found.get(lane.key)
            if old is not None and old.xy <= dist[j]:
                continue
            station = (i-self.base[idx]+t[j]) * (lane.length / (len(lane.xyz)-1))
            score = dist[j] + .25 * dz[j] + 36. * da[j]
            found[lane.key] = Fix(lane.key, float(station), float(dist[j]), float(dz[j]), float(score))
        return tuple(sorted(found.values(), key=lambda f: f.score))


class TrafficMap:
    """Immutable, locally queried geometry shared between predictor instances."""

    def __init__(self, path=DEFAULT_TRAFFIC_MAP):
        with np.load(path, allow_pickle=False) as bundle:
            metadata = json.loads(bundle["manifest"].tobytes())
            if metadata["schema"] != 1 or metadata["map_id"] != "SP_OW_Main":
                raise ValueError("unsupported PC traffic map")
            self.map_id = metadata["map_id"]
            self.version = metadata["input_mesh_set"]
            origins, deltas = bundle["origins"], bundle["steps"].T
        self.lanes = {}
        index = 0
        for k, (key, spec) in enumerate(metadata["lines"].items()):
            length, size, nxt, movement, turn = spec
            xyz = np.empty((size+1, 3), dtype=np.float64)
            xyz[0] = origins[k]
            np.cumsum(deltas[index:index+size], axis=0, out=xyz[1:])
            xyz[1:] += xyz[0]
            xyz *= .1
            xyz.flags.writeable = False
            self.lanes[key] = Lane(key, length, tuple(nxt), movement, turn, xyz)
            index += size
        if index != len(deltas) or any(not l.successors or set(l.successors) - self.lanes.keys()
                                       for l in self.lanes.values()):
            raise ValueError("incomplete PC traffic graph")
        self.grids = {kind: _SegmentGrid(l for l in self.lanes.values() if l.rail == rail)
                      for kind, rail in (("road", False), ("tram", True))}

    def locate(self, kind, position, yaw_deg, prior=(), dt=None):
        """Position is a ground contact for road traffic and the tram pivot for rail."""
        if kind not in self.grids:
            return ()
        fixes = self.grids[kind].locate(position, yaw_deg, 70., 100.)
        if not prior or dt is None or not 0 < dt <= .25:
            return fixes
        viable = []
        for fix in fixes:
            for old in prior:
                lane = self.lanes[old.lane]
                if fix.lane == old.lane:
                    progress = fix.s - old.s
                    if lane.rail and progress < -lane.length/2:
                        progress += lane.length
                elif fix.lane in lane.successors:
                    progress = lane.length - old.s + fix.s
                else:
                    continue
                if -50 <= progress <= 1400*dt + 75:
                    viable.append(fix)
                    break
        return tuple(viable) or fixes

    def selected(self, fix, movement_index, reservation_state):
        """Return one observed junction movement, or None to retain all legal branches."""
        if type(movement_index) is not int or movement_index < 0 or type(reservation_state) is not int:
            return None
        lane = self.lanes[fix.lane]
        if lane.movement is not None:
            return lane.key if reservation_state == 3 and lane.movement == movement_index else None
        if reservation_state != 2:
            return None
        matches = [n for n in lane.successors if self.lanes[n].movement == movement_index]
        return matches[0] if len(matches) == 1 else None

    def paths(self, fix, distance, selected=None):
        """Enumerate directed continuations. A choice constrains the first junction only."""
        lane = self.lanes[fix.lane]
        if lane.rail:
            yield (lane.key,)
            return
        pending = [((lane.key,), lane.length - fix.s)]
        while pending:
            path, covered = pending.pop()
            if covered >= distance:
                yield path
                continue
            options = self.lanes[path[-1]].successors
            if len(path) == 1 and selected in options:
                options = (selected,)
            for key in reversed(options):
                pending.append((path+(key,), covered+self.lanes[key].length))

    def sample(self, fix, path, travel):
        """Positions at forward station offsets on one legal route."""
        d = np.asarray(travel, dtype=float) + fix.s
        if len(path) == 1:
            return self.lanes[fix.lane].sample(d)
        out = np.empty((*d.shape, 3))
        start = 0.
        for i, key in enumerate(path):
            lane = self.lanes[key]
            end = start + lane.length
            mask = (d >= start) & ((d < end) if i < len(path)-1 else True)
            if mask.any():
                out[mask] = lane.sample(d[mask]-start)
            start = end
        return out


def load_traffic_map(path=DEFAULT_TRAFFIC_MAP):
    """Preloading with no argument warms predictors using the explicit default too."""
    return _cached_traffic_map(Path(path).resolve())


@lru_cache(maxsize=2)
def _cached_traffic_map(path):
    return TrafficMap(path)
