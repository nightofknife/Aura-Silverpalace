"""Revisit large residual pockets at full lattice resolution and from new parents."""

import argparse
import contextlib
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import numpy as np
from scipy.spatial import cKDTree

import city
from city import Region, REGION, LEVELS, region_result, samples, write
from district import District
from curves import Host
from audit_city import load_paths
from bake import trace
import json


def coverage(g, paths):
    points = [samples(g, e["line"]) for p in paths for e in [p["stem"], *p["turns"]]]
    if not points:
        return g.dist.copy()
    return np.minimum(g.distance(np.unique(np.concatenate(points))), g.dist)


def local_engine(g, ids, demand, base, paths):
    patch = Region.__new__(Region)
    patch.step = 50
    patch.xyz = g.xyz[ids]
    patch.room = g.room[ids]
    patch.tree = cKDTree(patch.xyz)
    patch.graph = g.graph[ids][:, ids]
    patch.dist = base[ids]
    patch.cores = lambda _: [np.arange(len(ids))]
    parents = [Host(p["id"], p["stem"]["line"], []) for p in paths]
    try:
        e = District(patch, city.surface, city.hosts + parents)
    except ValueError as ex:
        if "No same-level entry" in str(ex):
            return
        raise
    e.routes = paths
    e.coremask[:] = True
    e.distance[~demand[ids]] = 0.0
    e.caps = [p["stem"]["line"][tip * -1] for p in paths for tip in range(1 + int(p["through"]))]
    return e


def improve(work, key):
    folder = work / "baked"
    s = json.loads((folder / f"{key}.json").read_bytes())
    paths = load_paths(s)
    before = len(paths)
    with (work / "improved" / f"{key}.log").open("w") as log, contextlib.redirect_stdout(log):
        rows = np.fromfile(work / "regions" / f"{key}.dat", dtype=REGION)
        g = Region(rows)
        demand = g.dist > 420.0
        if key == 1:
            demand = np.load(work / "settlement.npy")
            g.cores = lambda _: [np.flatnonzero(demand)]
        floor = coverage(g, paths)
        bad = (floor > 1000) & demand
        # Most missing area first; clusters and heights come from the ground
        # data. Keep a halo in which new turns can meet established streets.
        ix = np.flatnonzero(bad)
        v = np.floor(g.xyz[ix, :2] / 8500).astype(int)
        tiles, counts = np.unique(v, axis=0, return_counts=True)
        for t in np.argsort(-counts):
            if counts[t] < 150:
                break
            box = (tiles[t] + 0.5) * 8500
            dxy = np.max(abs(g.xyz[:, :2] - box), axis=1)
            ids = np.flatnonzero(dxy < 12600.0)
            interior = demand & (dxy < 5000.0)
            if np.sum(interior & (floor > 1000)) < 100:
                continue
            cap = s["grade"] if key != 1 else 2
            threshold = LEVELS[cap - 1][1]
            prev = len(paths)
            e = local_engine(g, ids, demand, floor, paths)
            if not e:
                continue
            failed = np.zeros(len(e.p), bool)
            for _ in range(30):
                data = e.graph()
                if not data:
                    break
                score, merit = data
                eligible = (score > threshold) & (merit > 0) & interior[ids] & ~failed
                added = False
                for attempt in range(24):
                    if not eligible.any():
                        break
                    target = int(np.argmax(merit * eligible))
                    half = trace(e.prev, target)
                    if len(half) > 5:
                        a = e.parent[half[-1]][1:]
                        if e.add(half[::-1], cap, a, None):
                            added = True
                            break
                        # Try a nearer section of the same access.
                        for k in (50, 100, 155):
                            if k + 18 < len(half) and e.add(half[::-1][:k], cap, a, None):
                                added = True
                                break
                        if added:
                            break
                    blocked = e.tree.query_ball_point(e.p[target], 640.0)
                    eligible[blocked] = False
                    failed[blocked] = True
                if not added:
                    break
            if len(paths) > prev:
                new = [samples(g, o["line"]) for r in paths[prev:] for o in [r["stem"], *r["turns"]]]
                # Recompute only nearby values to choose the next window.
                from scipy.sparse.csgraph import dijkstra

                floor = np.minimum(
                    floor,
                    dijkstra(
                        g.graph, indices=np.unique(np.concatenate(new)), limit=22000.0, min_only=True
                    ),
                )
        q = region_result(key, g, paths, s["grade"], s["overlap"])
        write(work / "improved" / f"{key}.json", q)
    return key, len(paths) - before, s["after"]["coverage"], q["after"]["coverage"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for k in ("bundle", "tools", "work"):
        ap.add_argument(k, type=Path)
    ap.add_argument("--jobs", type=int, default=5)
    args = ap.parse_args()
    (args.work / "improved").mkdir(exist_ok=True)
    chosen = []
    for file in (args.work / "baked").glob("*.json"):
        s = json.loads(file.read_bytes())
        if not s["branches"] or s["after"]["coverage"] > 91.0 or s["cells"] - s["covered"] < 200:
            continue
        chosen.append((s["cells"] - s["covered"], s["id"]))
    with ProcessPoolExecutor(
        max_workers=args.jobs, initializer=city.init, initargs=(args.bundle, args.tools)
    ) as pool:
        for f in as_completed(
            [pool.submit(improve, args.work, k) for n, k in sorted(chosen, reverse=True)]
        ):
            print(*f.result(), flush=True)
