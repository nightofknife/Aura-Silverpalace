"""Contract the largest city-to-countryside component for candidate search.

Always return to the original 50 cm grid for statistics and Detour for proof.
Only the settlement demand mask uses the building projection.
"""

import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree
from PIL import Image
import cv2
import city
from city import Region, REGION, LEVELS, complexity, region_result, write
from district import District
from bake import trace, mean_access
from curves import arc


def built_up(rows, building, version):
    meta = json.loads(building.with_suffix(".json").read_bytes())
    if meta["revision"] != version or hashlib.sha256(building.read_bytes()).hexdigest() != meta["sha256"]:
        raise ValueError("building mask mismatch")
    x0, y0, x1, y1 = meta["box"]
    # A neighbourhood of 66 x 66 m must contain a cluster of buildings.
    mask = (
        cv2.resize(
            (np.asarray(Image.open(building)) > 0).astype("float32"),
            ((x1 - x0) // 100, (y1 - y0) // 100),
            interpolation=cv2.INTER_AREA,
        )
        > 0.18
    )
    mass = ndimage.uniform_filter(mask.astype("float32"), size=66, mode="constant")
    x = np.floor((rows["p"][:, 0] - x0) / 100).astype(int)
    y = np.floor((y1 - rows["p"][:, 1]) / 100).astype(int)
    if x.min() < 0 or y.min() < 0 or y.max() >= len(mask) or x.max() >= mask.shape[1]:
        raise ValueError("footprints do not cover urban fringe")
    return (mass[y, x] >= 0.035) & (rows["base"] > 420)


def compact(full, mask):
    # 2 m search cells with extra seeds at the actual curb. Voronoi
    # contraction uses the original surface graph, including narrow gates.
    p = full.xyz
    ij = np.floor(p[:, :2] / 200.0)
    ids = (ij[:, 0] + 5000) * 20000 + ij[:, 1]
    bias = np.linalg.norm(p[:, :2] - 200 * (ij + 0.5), axis=1) - np.minimum(full.room, 200) * 0.30
    rank = np.lexsort((bias, ids))
    best = rank[np.r_[True, np.diff(ids[rank]) != 0]]
    keep = np.unique(np.r_[best, np.flatnonzero(full.dist <= 10.0)])
    dist, _, owner = dijkstra(full.graph, indices=keep, min_only=True, return_predecessors=True)
    if np.any(owner < 0):
        raise ValueError("disconnected contraction")
    local = np.searchsorted(keep, owner).astype(np.int32)
    a = local[np.repeat(np.arange(len(p), dtype=np.int32), np.diff(full.graph.indptr))]
    b = local[full.graph.indices]
    sel = a < b
    code = np.unique(a[sel].astype(np.int64) * len(keep) + b[sel])
    a, b = code // len(keep), code % len(keep)
    g = Region.__new__(Region)
    g.xyz = p[keep].copy()
    g.room = full.room[keep].copy()
    g.dist = full.dist[keep].copy()
    g.step = 200.0
    g.tree = cKDTree(g.xyz)
    delta = g.xyz[a] - g.xyz[b]
    mat = csr_matrix((np.linalg.norm(delta, axis=1), (a, b)), shape=(len(keep), len(keep)))
    g.graph = mat + mat.T
    g.demand = mask[keep]
    return g


class Fringe(District):
    long_guide = None

    def guide_points(self, ids):
        if self.long_guide is not None:
            return self.long_guide.copy()
        coarse = self.p[ids]
        nearby = np.unique(
            np.concatenate(self.full.tree.query_ball_point(coarse, r=350.0)).astype(np.int32)
        )
        anchors = self.full.tree.query(coarse[[0, -1]])[1]
        if np.any(np.diff(anchors) == 0):
            return None
        i, j = np.searchsorted(nearby, anchors)
        dist, prev = dijkstra(self.fine[nearby][:, nearby], indices=i, return_predecessors=True)
        if not np.isfinite(dist[j]):
            return None
        return self.full.xyz[nearby[trace(prev, j)[::-1]]].copy()

    def spine(self, full, mask):
        # For a broad suburb all destinations may depend on a single long
        # ramp. Seed the longest well-served corridor before fitting side
        # links. Restrict demand to substantial built-up neighbourhoods.
        self.full = full
        self.fine = full.graph.copy()
        rank = mean_access(full.room)
        self.fine.data *= 0.5 * (np.repeat(rank, np.diff(self.fine.indptr)) + rank[self.fine.indices])
        dist, prev, origin = dijkstra(
            self.fine, indices=np.flatnonzero(full.dist == 0), min_only=True, return_predecessors=True
        )
        area = np.flatnonzero(mask)
        q = np.floor(full.xyz[area, :2] / 6000).astype(int)
        idx = (q[:, 0] + 1000) * 10000 + q[:, 1]
        _, inv, mass = np.unique(idx, return_inverse=True, return_counts=True)
        demand = area[(mass[inv] > 1800) & (full.room[area] > 200.0)]
        ranked = demand[np.argsort(-full.dist[demand])]
        ids = np.array(list(self.parent))
        tree = cKDTree(self.p[ids])
        applied = set()
        for i in ranked:
            if len(applied) >= 8:
                break
            owner = origin[i]
            if owner < 0 or owner in applied:
                continue
            applied.add(owner)
            near, root = tree.query(full.xyz[owner])
            if near > 100:
                continue
            root = ids[root]
            a = self.parent[root][1:]
            p = full.xyz[trace(prev, i)[::-1]]
            s = arc(p)
            for cutoff in (110000.0, 91000.0, 76000.0, 59000.0, 43500.0, 29000.0, 16000.0):
                j = min(len(p) - 1, np.searchsorted(s, cutoff))
                self.long_guide = p[: j + 1]
                end = self.tree.query(p[j])[1]
                if self.add(np.array([root, end]), 1, a, None):
                    self.long_guide = None
                    return
        self.long_guide = None

    def register(self, h, original=False):
        self.hosts[h.name] = h
        s = np.linspace(0, h.length, 1 + int(np.ceil(h.length / 32)))
        d, ids = self.tree.query(h.pos(s), distance_upper_bound=44 if original else 145.0)
        for k in np.flatnonzero(np.isfinite(d)):
            i = ids[k]
            if self.r[i] < 38 or min(s[k], h.length - s[k]) < 190.0:
                continue
            if i not in self.parent or d[k] < self.parent[i][0]:
                self.parent[i] = (d[k], h, s[k])

    def graph(self):
        data = super().graph()
        if data is None:
            return None
        score, merit = data
        # Search an outward wavefront rather than repeatedly fitting the
        # same kilometre of bends from a distant isolated endpoint.
        merit[~self.g.demand[self.pool]] = 0.0
        return score, merit

    def expand(self, stage, threshold):
        tried = np.zeros(len(self.p), bool)
        while True:
            data = self.graph()
            if data is None:
                break
            score, merit = data
            choice = (score >= threshold) & (merit > 0) & ~tried
            if stage == 3:
                choice &= self.refine
            if not choice.any():
                break
            extended = False
            for limit in (13000.0, 23500.0, np.inf):
                valid = choice & (score < limit)
                if not valid.any():
                    continue
                while valid.any():
                    i = int(np.argmax(merit * valid))
                    half = trace(self.prev, i)
                    s = arc(self.p[half])
                    if s[-1] < 21500 and self.proposal(i, stage):
                        extended = True
                        break
                    if s[-1] >= 21500:
                        a = self.parent[half[-1]][1:]
                        for length in [16000.0, 10900.0, 7400.0, 4400.0, 2800.0]:
                            k = np.searchsorted(s, s[-1] - length)
                            if self.add(half[k:][::-1], stage, a, None):
                                extended = True
                                break
                        if extended:
                            break
                        # Suppress candidates sharing that blocked approach.
                        done = np.flatnonzero(self.root == half[-1])
                        valid[done] = False
                        tried[done] = True
                    ids = self.tree.query_ball_point(self.p[i], 850.0 if s[-1] < 21500 else 2800.0)
                    valid[ids] = False
                    tried[ids] = True
                if extended:
                    break
                choice &= ~tried
            if not extended:
                break
            for q in self.routes[-1]["stem"]["line"][::25]:
                tried[self.tree.query_ball_point(q, 3100.0)] = False


def main():
    parser = argparse.ArgumentParser()
    for arg in ("bundle", "tools", "work", "building"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    root = args.work
    city.init(args.bundle, args.tools)
    rows = np.fromfile(root / "regions" / "1.dat", dtype=REGION)
    mask = built_up(rows, args.building, city.net.meta["revision"])
    np.save(root / "settlement.npy", mask)
    print("target", mask.sum(), complexity(rows["p"][mask]), flush=True)
    full = Region(rows)
    print("full", len(rows), flush=True)
    g = compact(full, mask)
    print("contracted", len(g.xyz), g.demand.sum(), flush=True)
    engine = Fringe(g, city.surface, city.hosts)
    pts = rows["p"][mask]
    grade, count = complexity(pts)
    deck = np.all(pts[1:, :2] == pts[:-1, :2], axis=1) & (np.abs(np.diff(pts[:, 2])) >= 192.0)
    if count:
        engine.refine = cKDTree(pts[1:][deck, :2]).query(engine.p[:, :2])[0] < 4800.0
    else:
        engine.refine = np.zeros(len(engine.p), bool)
    engine.spine(full, mask)
    engine.bridges(1, 3400)
    for stage in range(1, grade + 1):
        engine.expand(stage, LEVELS[stage - 1][1])
        write(root / "baked" / "1.partial", engine.routes)
        print("stage completed", stage, flush=True)
    full.cores = lambda d: [np.flatnonzero(mask)]
    result = region_result(1, full, engine.routes, grade, count)
    write(root / "baked" / "1.json", result)
    print("final", result["after"])


if __name__ == "__main__":
    main()
