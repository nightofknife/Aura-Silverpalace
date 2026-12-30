"""Layer-aware sampling and distance queries for the street-block bake."""

from pathlib import Path
import sys

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.spatial import cKDTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "tools"))
sys.path.insert(0, str(HERE.parent))
from street_data import StreetData as StreetData  # noqa: E402

CELL = np.dtype([("p", "<f8", 3), ("room", "<f8"), ("face", "<u4"), ("adj", "<u4", 4)])


def dists(p):
    return np.linalg.norm(np.diff(p[:, :2], axis=0), axis=1)


def interpolate(line, spacing):
    arc = np.r_[0, dists(line).cumsum()]
    seq = np.linspace(0, arc[-1], int(np.ceil(arc[-1] / spacing)) + 1)
    return np.stack([np.interp(seq, arc, c) for c in line.T], axis=-1)


def mains(net, step):
    e = net.edges
    ids = np.flatnonzero((e["kind"] < 3) & (e["start"] < e["end"]))
    return np.vstack([interpolate(net.line(i), step) for i in ids])


class Ground:
    def __init__(self, path, net):
        with open(path, "rb") as f:
            if f.read(64).decode() != net.meta["revision"]:
                raise ValueError("Ground revision mismatch")
            self.box = np.fromfile(f, dtype="<i4", count=5).tolist()
            cells = np.fromfile(f, dtype=CELL)
        self.step = self.box[-1]
        self.xyz = p = cells["p"].copy()
        self.room = cells["room"].copy()
        self.refs = cells["face"].copy()
        ids, slots = np.nonzero(cells["adj"] != 0xFFFFFFFF)
        dest = cells["adj"][ids, slots]
        distance = np.linalg.norm(p[ids] - p[dest], axis=1)
        g = csr_matrix((distance, (ids, dest)), shape=(len(p), len(p)))
        self.graph = g + g.T
        self.tree = cKDTree(p)
        main = mains(net, min(30, self.step / 2))
        du, iu = self.tree.query(main, distance_upper_bound=self.step * 0.83)
        self.seeds = np.unique(iu[np.isfinite(du)])
        self.dist = self.distance(self.seeds)
        self.linked = np.isfinite(self.dist)

    def distance(self, ids):
        return dijkstra(self.graph, indices=ids, min_only=True)

    def cores(self, offset):
        keep = np.flatnonzero(self.linked & (self.dist > offset))
        n, comp = connected_components(self.graph[keep][:, keep], directed=False)
        sizes = np.bincount(comp)
        order = keep[np.argsort(comp, kind="stable")]
        ends = sizes.cumsum()
        return [order[ends[i] - sizes[i] : ends[i]] for i in np.argsort(-sizes) if sizes[i] > 20]
