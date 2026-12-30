"""Re-read the published layer, prove the geometry and recompute its coverage."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from bake import Ground, StreetData, Surface, samples, summary, write
from curves import Host, primary, proof


def require(ok, message):
    if not ok:
        raise ValueError(message)


def runs(points, step):
    # At least one deck at these XY locations still lacks nearby service.
    # Coverage totals are per deck and are measured before XY projection.
    xy = np.unique(np.rint(points[:, :2] / step).astype(int), axis=0)
    xy = xy[np.lexsort((xy[:, 0], xy[:, 1]))]
    result = []
    for x, y in xy:
        if result and result[-1][1] == y and result[-1][0] + result[-1][2] == x:
            result[-1][2] += 1
        else:
            result.append([x, y, 1])
    return result


def joins(parent, route, turn):
    """Follow the actual outgoing host for 2 m, including a downstream fork."""
    pos = turn["tie"]["station"]
    sign = turn["direction"]
    order = (parent.s - pos) * sign
    extension = parent.p[(order > 6.0) & (order <= 230.0)][::sign]
    free = pos if sign < 0 else parent.length - pos
    if route and free < 180.0:
        outgoing = [q for q in route["turns"] if q["tip"] == int(sign > 0)]
        if outgoing:
            for branch in outgoing:
                extra = np.asarray(branch["line"])
                run = np.cumsum(np.linalg.norm(np.diff(extra[:, :2], axis=0), axis=1))
                yield np.vstack((extension, extra[1:][run < 230.0 - free]))
            return
    yield extension


def verify(s, g, surface, primary_hosts):
    h = dict(primary_hosts)
    visited = {}
    scope = g.cores(420)[0]
    require(len(scope) == s["cells"], "study mask changed")
    distance = g.dist[scope]
    require(
        [r["id"] for r in s["paths"]] == ["B" + str(i + 1) for i in range(len(s["paths"]))],
        "Duplicate or unsorted branch identifier",
    )
    require(
        len(s["levels"]) == 4 and {r["level"] for r in s["paths"]} == {1, 2, 3}, "Missing density variant"
    )
    parts = 0
    gaps = []
    align = []
    joined = 0
    for level, stat in enumerate(s["levels"]):
        visible = [r for r in s["paths"] if r["level"] <= level]
        entrances = {(r["id"], t["tip"]) for r in visible for t in r["turns"] if "edge" in t["tie"]}
        length = sum(e["length"] for r in visible for e in [r["stem"], *r["turns"]])
        require(
            len(visible) == stat["branches"]
            and len(entrances) == stat["entrances"]
            and round(length) == stat["length"],
            "Display totals are stale",
        )
        for r in s["paths"]:
            if r["level"] != level:
                continue
            stem = np.asarray(r["stem"]["line"])
            require(
                [v["direction"] for v in r["turns"]] == [-1, 1] * (2 if r["through"] else 1),
                "failed two-arm check",
            )
            covered = []
            for e in [r["stem"], *r["turns"]]:
                p = np.asarray(e["line"])
                test = proof(surface, p)
                require(test is not None, f"{s['id']} {r['id']} failed native resweep")
                require(
                    abs(e["length"] - test["length"]) < 0.1
                    and abs(e["clearance"] - test["clearance"]) < 1.0,
                    "geometry changed",
                )
                if "tie" in e:
                    tie = e["tie"]
                    parent = h[tie["host"]]
                    pos = tie["station"]
                    if parent.parts:
                        require(tie == parent.tie(pos), "inconsistent primary edge")
                    q = parent.pos(pos)
                    require(
                        np.linalg.norm(q[:2] - p[-1, :2]) < 0.1 and abs(q[2] - p[-1, 2]) < 45.0,
                        "turn not on its own host",
                    )
                    line = stem if e["tip"] == 0 else stem[::-1]
                    require(np.linalg.norm(p[0] - line[0]) < 1.0, "shared stem is open")
                    for continuation in joins(parent, visited.get(tie["host"]), e):
                        require(
                            len(continuation) > 0
                            and proof(surface, np.vstack((line[::-1], p[1:], continuation)), 120.0)
                            is not None,
                            f"{s['id']} {r['id']} failed join to {tie['host']}",
                        )
                        joined += 1
                    # The outgoing turn is tangent to the signed side of the
                    # host. Check with the stored knots, in both directions.
                    for a, b in [
                        (p[-1] - p[-2], e["direction"] * parent.direction(pos)),
                        (p[1] - p[0], line[0] - line[1]),
                    ]:
                        u, v = a[:2], b[:2]
                        align.append(
                            np.rad2deg(
                                np.arccos(np.clip(u @ v / (np.linalg.norm(u) * np.linalg.norm(v)), -1, 1))
                            )
                        )
                covered.append(samples(g, p))
                parts += 1
            h[r["id"]] = Host(r["id"], stem, [])
            visited[r["id"]] = r
            distance = np.minimum(distance, g.distance(np.unique(np.concatenate(covered)))[scope])
        measured = summary(distance)
        require(all(measured[k] == stat[k] for k in measured), "coverage changed")
        gaps.append(runs(g.xyz[scope][distance > 1000], g.step))
    require(max(align) < 6.0, "tangent discontinuity")
    s["gaps"] = gaps
    s["sampleStep"] = g.step
    return dict(
        site=s["name"],
        curves=parts,
        checked_directions=parts * 2,
        max_join_deg=round(float(max(align)), 2),
        joins=len(align),
        joined_paths=joined,
        measures=s["levels"],
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ["bundle", "tools", "work", "source", "out"]:
        ap.add_argument(key, type=Path)
    args = ap.parse_args()
    m = args.bundle / "map"
    net = StreetData(m)
    layer = json.loads(args.source.read_bytes())
    require(
        layer["revision"] == net.meta["revision"]
        and layer["street_sha"] == hashlib.sha256((m / "streets.bin").read_bytes()).hexdigest(),
        "wrong base",
    )
    hosts = {h.name: h for h in primary(net)}
    report = []
    with Surface(args.tools / "sc_junction.dll", m, net.meta["revision"]) as surface:
        for site in layer["sites"]:
            g = Ground(args.work / (site["id"] + ".dat"), net)
            report.append(verify(site, g, surface, hosts))
            print(report[-1])
    args.out.mkdir(parents=True, exist_ok=True)
    write(args.out / "blocks.json", layer)
    write(args.out / "audit.json", report)


if __name__ == "__main__":
    main()
