"""Batch baking on every connected V9 interior. No actor or simulator access."""

import argparse
import contextlib
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy.sparse import csr_matrix
from scipy.spatial import cKDTree

from ground import CELL, Ground, StreetData
from curves import primary, proof
from bake import Block, LEVELS, samples, summary, write
from audit import joins, runs
from junction_surface import Surface

REGION = np.dtype(CELL.descr + [("base", "<f8"), ("global_id", "<u4")])


def load_graph(rows):
    # Construct the bidirectional graph only for the current block.
    row, col = np.nonzero(rows["adj"] != 0xFFFFFFFF)
    other = rows["adj"][row, col]
    p = rows["p"]
    cost = np.linalg.norm(p[row] - p[other], axis=1)
    m = csr_matrix((cost, (row, other)), shape=(len(p), len(p)))
    return m + m.T


class Region(Ground):
    def __init__(self, rows):
        self.step = 50
        self.xyz = rows["p"].copy()
        self.room = rows["room"].copy()
        self.dist = rows["base"].copy()
        self.graph = load_graph(rows)
        self.tree = cKDTree(self.xyz)

    def cores(self, offset):
        return [np.flatnonzero(self.dist > offset)]


def complexity(pts):
    # Only count vertically distinct surfaces with a full capsule of headroom.
    # A long uphill road on a single surface is still an ordinary block.
    idx = np.lexsort((pts[:, 2], pts[:, 1], pts[:, 0]))
    q = pts[idx]
    repeated = np.all(q[1:, :2] == q[:-1, :2], axis=1) & (q[1:, 2] - q[:-1, 2] >= 192.0)
    count = int(repeated.sum())
    span = np.ptp(q[:, 2])
    dense = bool(span >= 300.0 and count >= 32 and (count >= 100 or count >= 0.003 * len(pts)))
    return (3 if dense else 2), count


def seam_test(section, arms, hosts, old, surface):
    angle = 0.0
    count = 0
    for a in arms:
        tie = a["tie"]
        h = hosts[tie["host"]]
        pos = tie["station"]
        if h.parts and h.tie(pos) != tie:
            return None
        p = a["line"]
        q = h.pos(pos)
        if np.linalg.norm(p[-1, :2] - q[:2]) >= 0.1 or abs(p[-1, 2] - q[2]) >= 45.0:
            return None
        out = section["line"] if a["tip"] == 0 else section["line"][::-1]
        if np.linalg.norm(p[0] - out[0]) >= 1.0:
            return None
        for u, v in ((p[-1] - p[-2], a["direction"] * h.direction(pos)), (p[1] - p[0], out[0] - out[1])):
            cosine = u[:2] @ v[:2] / (np.linalg.norm(u[:2]) * np.linalg.norm(v[:2]))
            angle = max(angle, float(np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0)))))
        if angle >= 6.0:
            return None
        for extension in joins(h, old.get(tie["host"]), a):
            if not len(extension) or not proof(surface, np.vstack((out[::-1], p[1:], extension)), 120.0):
                return None
            count += 1
    return count, angle


class CityBlock(Block):
    def __init__(self, g, surface, hosts):
        self.hosts = {}
        self.failed = set()
        super().__init__(g, surface, hosts)

    def register(self, host, original=False):
        self.hosts[host.name] = host
        super().register(host, original)

    def compatible(self, curves):
        if not super().compatible(curves):
            return False
        return (
            seam_test(curves[0], curves[1:], self.hosts, {x["id"]: x for x in self.routes}, self.surface)
            is not None
        )

    def add(self, ids, stage, a, b):
        # Unchanged failed guides can recur between density passes.
        k = (ids.tobytes(), a[0].name, a[1], (b[0].name, b[1]) if b else None)
        if k in self.failed:
            return False
        if super().add(ids, stage, a, b):
            return True
        self.failed.add(k)
        return False

    def proposal(self, i, stage):
        # Advance in sections if the farthest candidate is behind several
        # walls. Every intermediate section needs actual parent attachments.
        if super().proposal(i, stage):
            return True
        if self.distance.max() < 6500:
            return False
        from bake import trace

        route = trace(self.prev, i)[::-1]
        if len(route) < 115:
            return False
        for k in (105, 66):
            if self.add(route[:k], stage, self.parent[route[0]][1:], None):
                return True
        return False


def init(bundle, tools):
    global net, hosts, surface
    m = Path(bundle) / "map"
    net = StreetData(m)
    hosts = list(primary(net))
    surface = Surface(Path(tools) / "sc_junction.dll", m, net.meta["revision"])


def path_stats(paths):
    parts = [q for r in paths for q in [r["stem"], *r["turns"]]]
    return dict(
        branches=len(paths),
        through=sum(r["through"] for r in paths),
        curves=len(parts),
        entrances=sum("edge" in t["tie"] for r in paths for t in r["turns"]) // 2,
        length=round(sum(q["length"] for q in parts)),
        narrow=sum(q["clearance"] < 56.7 for q in parts),
        slow=sum(q["radius"] < 450 for q in parts),
    )


def region_result(key, g, paths, grade, overlap):
    core = g.cores(420)[0]
    pts = g.xyz[core]
    allpoints = np.vstack([pts] + [e["line"] for r in paths for e in [r["stem"], *r["turns"]]])
    d = g.dist[core].copy()
    points = [samples(g, e["line"]) for r in paths for e in [r["stem"], *r["turns"]]]
    if points:
        d = np.minimum(d, g.distance(np.unique(np.concatenate(points)))[core])
    return dict(
        id=key,
        grade=grade,
        overlap=overlap,
        cells=len(core),
        before=summary(g.dist[core]),
        after=summary(d),
        covered=int((d <= 1000).sum()),
        baseCovered=int((g.dist[core] <= 1000).sum()),
        gaps=runs(pts[d > 1000], 50),
        box=np.r_[allpoints.min(0)[:2], allpoints.max(0)[:2]],
        heights=[round(pts[:, 2].min()), round(pts[:, 2].max())],
        paths=paths,
        **path_stats(paths),
    )


def single(key, work):
    started = perf_counter()
    filename = work / "baked" / f"{key}.json"
    temp = filename.with_suffix(".tmp")
    rows = np.fromfile(work / "regions" / f"{key}.dat", dtype=REGION)
    g = Region(rows)
    core = g.cores(420)[0]
    grade, overlap = complexity(g.xyz[core])
    paths = []
    with (work / "baked" / f"{key}.log").open("w") as log, contextlib.redirect_stdout(log):
        if len(core) >= 32 and np.sum(g.dist[core] > 1000) >= 32:
            try:
                engine = CityBlock(g, surface, hosts)
            except ValueError as ex:
                if "No same-level entry" not in str(ex):
                    raise
            else:
                for stage in range(1, grade + 1):
                    engine.grow(stage, LEVELS[stage - 1][1])
                paths = engine.routes
    result = region_result(key, g, paths, grade, overlap)
    write(temp, result)
    temp.replace(filename)
    return (
        key,
        grade,
        len(paths),
        len(core),
        result["after"]["coverage"],
        round(perf_counter() - started, 2),
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ["bundle", "tools", "work"]:
        ap.add_argument(key, type=Path)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--stop", type=int, default=1000000)
    ap.add_argument("--only", nargs="+", type=int)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()
    root = args.work
    (root / "baked").mkdir(parents=True, exist_ok=True)
    ids = sorted(int(q.stem) for q in (root / "regions").glob("*.dat"))
    chosen = [
        i
        for i in ids
        if args.start <= i <= args.stop
        and (not args.only or i in args.only)
        and not (args.resume and (root / "baked" / f"{i}.json").exists())
    ]
    print("blocks", len(chosen), flush=True)
    errors = []
    with ProcessPoolExecutor(
        max_workers=args.jobs, initializer=init, initargs=(args.bundle, args.tools)
    ) as pool:
        tasks = {pool.submit(single, i, root): i for i in chosen}
        for done in as_completed(tasks):
            try:
                print("finished", *done.result(), flush=True)
            except Exception as ex:
                errors.append(tasks[done])
                print("error", tasks[done], str(ex), str(ex.__cause__), flush=True)
    if errors:
        raise RuntimeError(errors)


if __name__ == "__main__":
    main()
