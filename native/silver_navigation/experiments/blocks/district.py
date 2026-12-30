"""Keep full-resolution seam proofs while accelerating search in large compounds."""

import argparse
import contextlib
from pathlib import Path
import time
import numpy as np
import city
from city import Region, CityBlock, REGION, LEVELS, complexity, write, region_result
from bake import trace
from curves import arc


class District(CityBlock):
    def grow_large(self, stage, threshold):
        # Cache failures in the unmodified neighbourhood until a fresh
        # candidate provides a closer way in. Never skip a whole district.
        self.bridges(stage, threshold)
        failed = np.zeros(len(self.p), bool)
        while True:
            data = self.graph()
            if data is None:
                break
            score, merit = data
            valid = (score >= threshold) & (merit > 0) & ~failed
            while valid.any():
                i = int(np.argmax(valid * merit))
                if self.proposal(i, stage):
                    new = self.routes[-1]["stem"]["line"]
                    for p in new[::10]:
                        failed[self.tree.query_ball_point(p, 1800.0)] = False
                    break
                mask = self.tree.query_ball_point(self.p[i], 550.0)
                valid[mask] = False
                failed[mask] = True
            else:
                break
        if stage == 2:
            self.bridges(stage, LEVELS[-1][1])

    def proposal(self, i, stage):
        half = trace(self.prev, i)
        s = arc(self.p[half])
        if s[-1] < 650:
            return False
        a = self.parent[half[-1]][1:]
        if s[-1] < 8000:
            # Avoid allocating a second search over the entire district if
            # there is no alternative entrance in range.
            if np.any(
                (np.linalg.norm(self.p[self.targets] - self.p[i], axis=1) < s[-1] * 1.65)
                & (np.linalg.norm(self.p[self.targets] - self.p[half[-1]], axis=1) > 1400)
            ):
                other = self.second(half)
                if other is not None and self.add(
                    np.r_[half[::-1], other[1:]], stage, a, self.parent[other[-1]][1:]
                ):
                    return True
        # Build out from the already connected side of a difficult section.
        for limit in (17500.0, 10300.0, 6700.0, 4200.0, 2600.0):
            if limit < 17500.0 and limit > s[-1] - 600:
                continue
            k = np.searchsorted(s, s[-1] - limit)
            if self.add(half[k:][::-1], stage, a, None):
                return True
        return False

    def second(self, route):
        # Restrict the alternate search spatially, but use original
        # directed-neighbour costs and indices inside this search window.
        p = self.p[route]
        length = arc(p)[-1]
        ids = np.sort(self.tree.query_ball_point(p[0], 2.1 * length + 850.0))
        first = self.cost[ids][:, ids]
        a = np.repeat(np.arange(len(ids)), np.diff(first.indptr))
        b = first.indices
        orig = (self.p, self.cost, self.src, self.dst, self.targets)
        keep = np.isin(ids, self.targets)
        self.p, self.cost, self.src, self.dst, self.targets = (
            self.p[ids],
            first,
            a,
            b,
            np.flatnonzero(keep),
        )
        try:
            alt = super().second(np.searchsorted(ids, route))
            return ids[alt] if alt is not None else None
        finally:
            self.p, self.cost, self.src, self.dst, self.targets = orig


def run(key, root):
    t = time.perf_counter()
    rows = np.fromfile(root / "regions" / f"{key}.dat", dtype=REGION)
    g = Region(rows)
    core = g.cores(420.0)[0]
    grade, overlap = complexity(g.xyz[core])
    with (root / "baked" / f"{key}.log").open("w") as f, contextlib.redirect_stdout(f):
        engine = District(g, city.surface, city.hosts)
        for stage in range(1, grade + 1):
            engine.grow_large(stage, LEVELS[stage - 1][1])
            print("done", stage, round(time.perf_counter() - t, 1), flush=True)
            write(root / "baked" / f"{key}.partial", engine.routes)
        result = region_result(key, g, engine.routes, grade, overlap)
    write(root / "baked" / f"{key}.json", result)
    return key, len(engine.routes), result["after"], round(time.perf_counter() - t, 1)


if __name__ == "__main__":
    from concurrent.futures import ProcessPoolExecutor, as_completed

    parser = argparse.ArgumentParser()
    for arg in ("bundle", "tools", "work"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--ids", nargs="+", type=int, default=[2, 3, 4])
    args = parser.parse_args()
    (args.work / "baked").mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(
        max_workers=3, initializer=city.init, initargs=(args.bundle, args.tools)
    ) as pool:
        for job in as_completed([pool.submit(run, i, args.work) for i in args.ids]):
            print(job.result(), flush=True)
