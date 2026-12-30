"""Try other curb stations at residual deep pockets after the main passes."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
import numpy as np
from scipy.sparse.csgraph import dijkstra

import city
from city import Region, REGION, LEVELS, CityBlock, write, region_result
from bake import trace


def extra(work, key):
    s = json.loads((work / "baked" / f"{key}.json").read_bytes())
    g = Region(np.fromfile(work / "regions" / f"{key}.dat", dtype=REGION))
    stage = s["grade"]
    threshold = LEVELS[stage - 1][1]
    if g.dist.max() < threshold:
        return None
    try:
        b = CityBlock(g, city.surface, city.hosts)
    except ValueError as err:
        if "No same-level entry" in str(err):
            return (key, "no station")
        raise
    targets = np.flatnonzero((g.dist[b.pool] >= threshold) & (b.r >= 55))
    # A deep pocket can end at a wall. Keep the same depth trigger but
    # terminate up to five metres earlier at a point with enough room.
    if not len(targets):
        targets = np.flatnonzero((g.dist[b.pool] >= max(1000.0, threshold - 500.0)) & (b.r >= 55))
    if not len(targets):
        return (key, "no room")
    rank = g.dist[b.pool] + np.minimum(b.r, 260.0)
    tested = 0
    for target in sorted(targets, key=lambda i: -rank[i]):
        if rank[target] < 0:
            continue
        rank[b.tree.query_ball_point(b.p[target], 500.0)] = -1
        distance, prev = dijkstra(b.cost, indices=target, return_predecessors=True)
        choices = []
        for i in sorted(b.parent, key=lambda i: distance[i]):
            if not np.isfinite(distance[i]):
                break
            if any(np.linalg.norm(b.p[i] - b.p[j]) < 150.0 for j in choices):
                continue
            choices.append(i)
            ids = trace(prev, i)
            if b.add(ids, stage, b.parent[i][1:], None):
                b.grow(stage, threshold)
                result = region_result(key, g, b.routes, stage, s["overlap"])
                write(work / "improved" / f"{key}.json", result)
                return (key, len(b.routes), result["after"]["coverage"])
            tested += 1
            if len(choices) >= 10:
                break
        if tested >= 60:
            break
    return key, "no dual turn", tested


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for k in ("bundle", "tools", "work"):
        ap.add_argument(k, type=Path)
    args = ap.parse_args()
    with ProcessPoolExecutor(
        max_workers=4, initializer=city.init, initargs=(args.bundle, args.tools)
    ) as pool:
        jobs = []
        from audit_city import LaneStudy

        lanes = LaneStudy(args.bundle / "map")
        for item in (args.work / "baked").glob("*.json"):
            r = json.loads(item.read_bytes())
            if r["branches"] or r["cells"] - r["baseCovered"] < 32:
                continue
            rows = np.fromfile(args.work / "regions" / f"{r['id']}.dat", dtype=REGION)
            near, between = lanes.roadside(rows["p"][rows["base"] > 420])
            if near > 0.70 and between > 0.32:
                continue
            jobs.append(pool.submit(extra, args.work, r["id"]))
        for f in as_completed(jobs):
            if f.result():
                print(f.result(), flush=True)
