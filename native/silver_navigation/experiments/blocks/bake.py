"""Offline nested trials, separate from the runtime R3.1 graph."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree
from shapely import LineString

from ground import Ground, StreetData, dists, interpolate
from curves import Host, arc, at, fit, primary
from junction_surface import Surface

# Survey windows only. Entrances, topology, floor layers, turns and branches
# are all selected from the inputs. No entrance or waypoints are supplied.
SITES = {
    "40": ("临河区", "密集巷道", [136000, 23200, 161000, 36300]),
    "28": ("布客区北侧", "围合庭院", [118000, 92600, 134900, 111400]),
    "14": ("首冠区", "多层环廊", [33800, 82700, 49800, 111500]),
}
LEVELS = [("疏", 3400), ("中", 2040), ("密", 1180)]


def samples(g, line):
    ds, ids = g.tree.query(interpolate(line, g.step * 0.48), distance_upper_bound=g.step * 0.83)
    return np.unique(ids[np.isfinite(ds)])


def trace(prev, i):
    chain = [i]
    while prev[chain[-1]] >= 0:
        chain.append(prev[chain[-1]])
    return np.asarray(chain)


def summary(distance):
    return dict(
        coverage=round(100 * np.mean(distance <= 1000), 2),
        p90=round(np.percentile(distance, 90)),
        median=round(np.median(distance)),
    )


def mean_access(room):
    # Pull the search towards the clearance ridge, while permitting compact
    # links through doors. Saturation avoids a zigzag in a large courtyard.
    return 1.0 + 1.6 * np.exp(-room / 135.0) + 4.0 * np.maximum(0.0, 1 - room / 100.0) ** 2


class Block:
    def __init__(self, g, surface, hosts):
        self.g, self.surface = g, surface
        self.core = g.cores(420)[0]
        self.base = g.dist[self.core]
        # Include the outer 4.2 m verge and the approach to the street, but
        # never route through the adjacent block at the far side of a lane.
        self.pool = np.flatnonzero(g.distance(self.core) < 690.0)
        self.p = g.xyz[self.pool]
        self.r = g.room[self.pool]
        self.tree = cKDTree(self.p)
        self.coremask = np.isin(self.pool, self.core)
        self.gr = g.graph[self.pool][:, self.pool].tocsr()
        self.src = a = np.repeat(np.arange(len(self.p)), np.diff(self.gr.indptr))
        self.dst = b = self.gr.indices
        self.cost = self.gr.copy()
        scale = mean_access(self.r)
        dz = np.abs(self.p[a, 2] - self.p[b, 2]) / self.gr.data
        self.cost.data *= 0.5 * (scale[a] + scale[b]) + dz * dz * 3.0
        self.routes, self.parent = [], {}
        self.distance = self.base.copy()
        self.caps = []
        self.rejected = set()
        for h in hosts:
            if np.all(h.p[:, :2].max(0) >= self.p[:, :2].min(0) - 80) and np.all(
                h.p[:, :2].min(0) <= self.p[:, :2].max(0) + 80
            ):
                self.register(h, True)
        if not self.parent:
            raise ValueError("No same-level entry from R3.1")

    def register(self, host, original=False):
        # Joining R3.1 records the edge and the exact distance along it.
        s = np.linspace(0, host.length, 1 + int(np.ceil(host.length / 18)))
        q = host.pos(s)
        dist, ids = self.tree.query(q, distance_upper_bound=43.0)
        for k in np.flatnonzero(np.isfinite(dist)):
            i, u = ids[k], s[k]
            if self.r[i] < 38 or min(u, host.length - u) < (150 if original else 190):
                continue
            if i not in self.parent or dist[k] < self.parent[i][0]:
                self.parent[i] = (dist[k], host, u)

    def graph(self):
        # Suppress repeated merges at one mouth. Clearance dominates the cost
        # of a sample, then grade and total travel distance.
        ids = np.asarray(sorted(self.parent), dtype=np.int32)
        if self.caps:
            far = cKDTree(self.caps).query(self.p[ids])[0]
            ids = ids[far >= 485.0]
        if not len(ids):
            return None
        dist, prev, root = dijkstra(self.cost, indices=ids, min_only=True, return_predecessors=True)
        self.targets, self.prev, self.root = ids, prev, root
        score = np.zeros(len(self.p))
        score[self.coremask] = self.distance
        # Medial samples represent the adjacent passage, not a wall recess.
        score[~self.coremask | ~np.isfinite(dist)] = 0.0
        merit = score + np.minimum(self.r, 340.0) * 1.3
        merit[(self.r < 64.0) | (score < 550)] = 0.0
        return score, merit

    def second(self, route):
        # Prefer a through passage. Look for a different portal with a
        # similarly short trip and no backtracking on the first half.
        p = self.p[route]
        s = arc(p)
        if s[-1] < 835:
            return
        barrier = cKDTree(p).query(self.p, distance_upper_bound=440.0)[0]
        rad = np.linalg.norm(self.p - p[0], axis=1)
        avoid = np.clip(1.0 - barrier / 440.0, 0.0, 1.0) ** 2 * np.minimum(1.0, rad / 370.0)
        unit = at(p, s, 365.0) - p[0]
        delta = self.p - p[0]
        ahead = delta @ unit / max(1.0, np.linalg.norm(unit))
        avoid += np.where(
            (rad < 475.0) & (rad > 30.0), np.clip(0.16 + ahead / np.maximum(rad, 1.0), 0.0, 1.0), 0.0
        )
        w = self.cost.copy()
        w.data *= 1 + 7.0 * (avoid[self.src] + avoid[self.dst])
        dist, prev = dijkstra(w, indices=route[0], return_predecessors=True, limit=2.6 * s[-1] + 2200.0)
        ranked = self.targets[np.argsort(dist[self.targets])]
        for i in ranked:
            if not np.isfinite(dist[i]):
                return
            if np.linalg.norm(self.p[i] - p[-1]) < 1300:
                continue
            alt = trace(prev, i)[::-1]
            if np.min(barrier[alt[rad[alt] > 650]], initial=1.0e8) < 285:
                continue
            if dists(self.p[alt]).sum() > 1.94 * s[-1] + 800:
                continue
            return alt

    def bridges(self, stage, threshold):
        """Fit cross-block cuts before spending the density budget on spurs.

        Each terminal is proposed by the inland area served, not just by the
        width of the verge. Prefer a direct link between opposite streets.
        Stop competing with a path already serving the same interior cells.
        """
        for _ in range(7):
            if self.graph() is None:
                return
            depth = np.zeros(len(self.p))
            depth[self.coremask] = self.distance
            demand = (depth > 760.0) & (self.root >= 0)
            votes = np.bincount(
                self.root[demand], weights=np.minimum(depth[demand] / 1200.0, 2.0), minlength=len(self.p)
            )
            candidates = []
            for i in np.argsort(-votes):
                if votes[i] < 12 or len(candidates) >= 24:
                    break
                if all(np.linalg.norm(self.p[i] - self.p[j]) > 1150 for j in candidates):
                    candidates.append(i)
            if len(candidates) < 2:
                return
            # Avoid running along a street just to join a second street.
            w = self.cost.copy()
            penalty = np.maximum(0.0, 1.0 - depth / 575.0)
            w.data *= 1.0 + 2.0 * (penalty[self.src] + penalty[self.dst])
            _, prev = dijkstra(w, indices=candidates, return_predecessors=True)
            options = []
            for j, a in enumerate(candidates):
                for b in candidates[:j]:
                    if (min(a, b), max(a, b)) in self.rejected:
                        continue
                    if self.parent[a][1] is self.parent[b][1]:
                        continue
                    chord = np.linalg.norm(self.p[a] - self.p[b])
                    if chord < 1650 or prev[j, b] < 0:
                        continue
                    route = trace(prev[j], b)[::-1]
                    length = dists(self.p[route]).sum()
                    d = depth[route]
                    if (
                        length > 1.7 * chord
                        or d.max() < min(threshold * 0.66, 1900.0)
                        or np.mean(d > 540.0) < 0.5
                    ):
                        continue
                    alignment = 1.0
                    for i in (a, b):
                        _, host, u = self.parent[i]
                        alignment -= 0.23 * abs(host.direction(u) @ (self.p[a] - self.p[b])) / chord
                    rank = (
                        np.minimum(d, 2500.0).sum()
                        / length
                        * chord**0.7
                        * (chord / length) ** 2
                        * alignment
                        * np.mean(np.minimum(self.r[route] / 200.0, 1.0))
                    )
                    options.append((rank, route))
            for rank, ids in sorted(options, key=lambda v: -v[0])[:10]:
                i, j = ids[0], ids[-1]
                if self.add(ids, stage, self.parent[i][1:], self.parent[j][1:]):
                    break
                self.rejected.add((min(i, j), max(i, j)))
            else:
                return

    def proposal(self, i, stage):
        half = trace(self.prev, i)
        if len(half) < 6:
            return False
        a = self.parent[half[-1]][1:]
        other = self.second(half)
        for through in [True, False] if other is not None else [False]:
            if through:
                ids = np.r_[half[::-1], other[1:]]
                b = self.parent[other[-1]][1:]
            else:
                ids = half[::-1]
                b = None
            if self.add(ids, stage, a, b):
                return True
        return False

    def guide_points(self, ids):
        return self.p[ids].copy()

    def add(self, ids, stage, a, b):
        through = b is not None
        if len(ids) > 1:
            guide = self.guide_points(ids)
            if guide is None:
                return False
            guide[0] = a[0].pos(a[1])
            if b:
                guide[-1] = b[0].pos(b[1])
            if dists(guide).sum() < 790 or np.percentile(self.g.dist[self.pool[ids]], 90) < 900.0:
                return False
            result = fit(self.surface, guide, a, b)
            if not result:
                return False
            stem, turns = result
            if len(turns) != (4 if through else 2):
                return False
            curves = [stem] + turns
            if not self.compatible(curves):
                return False
            linked = np.unique(np.concatenate([samples(self.g, part["line"]) for part in curves]))
            # A branch must open up new space on this floor. Keep common
            # measurement cells across all three densities.
            dist = np.minimum(self.distance, self.g.distance(linked)[self.core])
            saving = (self.distance - dist).sum() * self.g.step**2 / 1.0e6
            length = sum(c["length"] for c in curves)
            # Discount lines which merely shadow an already accessible
            # sidewalk. Require 0.6 m² of new 10 m service per metre of road.
            gained = (
                np.count_nonzero((self.distance > 1000) & (dist <= 1000)) * (self.g.step / 100.0) ** 2
            )
            if saving < max(175, length * 0.079) or gained < max(8.0, 0.6 * length / 100.0):
                return False
            self.distance = dist
            name = "B" + str(len(self.routes) + 1)
            self.routes.append(dict(id=name, level=stage, through=through, stem=stem, turns=turns))
            self.register(Host(name, stem["line"], []))
            self.caps.append(a[0].pos(a[1]))
            if b:
                self.caps.append(b[0].pos(b[1]))
            print(
                name,
                stage,
                round(stem["length"] / 100, 1),
                "through" if through else "spur",
                len(turns),
                summary(dist),
                flush=True,
            )
            return True
        return False

    def compatible(self, curves):
        # Two distinct decks can cross in XY. A same-deck crossing must be
        # an actual graph tie, never a line drawn over another line.
        existing = [v["line"] for r in self.routes for v in [r["stem"], *r["turns"]]]
        for item in curves:
            p = item["line"]
            line = LineString(p[:, :2])
            if not line.is_simple:
                return False
            for q in existing:
                old = LineString(q[:, :2])
                hit = line.intersection(old)
                if hit.is_empty:
                    continue
                if hit.geom_type not in ("Point", "MultiPoint"):
                    return False
                for pt in getattr(hit, "geoms", [hit]):
                    if min(pt.distance(LineString(p[:2, :2])), pt.distance(LineString(p[-2:, :2]))) < 0.5:
                        continue
                    z = at(p, arc(p), line.project(pt))[2]
                    z2 = at(q, arc(q), old.project(pt))[2]
                    if abs(z - z2) < 192:
                        return False
            existing.append(p)
        return True

    def grow(self, stage, threshold):
        self.bridges(stage, threshold)
        tried = 0
        while len(self.routes) < 60:
            result = self.graph()
            if result is None:
                break
            score, merit = result
            permit = (score >= threshold) & (merit > 0)
            while np.any(permit):
                i = np.argmax(merit * permit)
                tried += 1
                if self.proposal(i, stage):
                    break
                permit[self.tree.query_ball_point(self.p[i], 490.0)] = False
            else:
                break
            if tried > 140:
                break
        print("stage", stage, "tries", tried, flush=True)
        # A two-ended path is worth considering before an equally shallow
        # dead end. Candidate mouths may only have appeared in this round.
        if stage == 2:
            self.bridges(stage, LEVELS[-1][1])
        parts = [e for rec in self.routes for e in [rec["stem"], *rec["turns"]]]
        entry = {
            (r["id"], t["tip"])
            for r in self.routes
            for t in r["turns"]
            if not t["tie"]["host"].startswith("B")
        }
        return dict(
            **summary(self.distance),
            branches=len(self.routes),
            entrances=len(entry),
            length=round(sum(a["length"] for a in parts)),
        )


def write(path, data):
    def cast(o):
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, np.generic):
            return o.item()
        raise ValueError(type(o))

    path.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, default=cast, separators=(",", ":")),
        encoding="utf-8",
    )


def trial(net, surface, hosts, src, dest, key):
    zone, label, box = SITES[key]
    g = Ground(src, net)
    if g.box != [*box, 50]:
        raise ValueError("Grid bounds or resolution changed")
    b = Block(g, surface, hosts)
    measures = [dict(**summary(b.base), branches=0, entrances=0, length=0)]
    pts = g.xyz[b.core]
    print(key, label, len(pts), "samples", measures, flush=True)
    for level, (_, spacing) in enumerate(LEVELS, 1):
        measures.append(b.grow(level, spacing))
    layers = len(pts) - len(np.unique(pts[:, :2], axis=0))
    p = np.vstack([e["line"] for r in b.routes for e in [r["stem"], *r["turns"]]])
    extent = np.vstack([pts, p])
    study = dict(
        id=key,
        name=label,
        zone=zone,
        window=box,
        box=np.r_[extent.min(0)[:2], extent.max(0)[:2]],
        cells=len(pts),
        overlap=layers,
        levels=measures,
        paths=b.routes,
        heights=[round(p[:, 2].min()), round(p[:, 2].max())],
    )
    write(dest / (key + ".json"), study)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundle", type=Path)
    ap.add_argument("tools", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--sites", nargs="+", default=list(SITES), choices=SITES)
    ap.add_argument("--reuse", action="store_true")
    args = ap.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    m = args.bundle / "map"
    net = StreetData(m)
    hosts = list(primary(net))
    with Surface(args.tools / "sc_junction.dll", m, net.meta["revision"]) as surface:
        for k in args.sites:
            src = args.work / (k + ".dat")
            if not args.reuse:
                subprocess.run(
                    [args.tools / "sc_block_grid.exe", m, src, *map(str, SITES[k][2]), "50"], check=True
                )
            trial(net, surface, hosts, src, args.out, k)
    if args.sites == list(SITES):
        source = hashlib.sha256((m / "streets.bin").read_bytes()).hexdigest()
        write(
            args.out / "blocks.json",
            dict(
                revision=net.meta["revision"],
                street_sha=source,
                levels=LEVELS,
                sites=[json.loads((args.out / (i + ".json")).read_bytes()) for i in SITES],
            ),
        )


if __name__ == "__main__":
    main()
