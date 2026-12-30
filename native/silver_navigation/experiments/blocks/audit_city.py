"""Reopen frozen V9 secondary geometry and verify physical and graph joins."""

import argparse
import csv
import hashlib
import json
import struct
from pathlib import Path
import numpy as np
from scipy.spatial import cKDTree
from shapely import LineString, STRtree
from city import REGION, Region, region_result, seam_test, complexity
from curves import Host, arc, at, primary, proof
from ground import StreetData
from bake import LEVELS, write
from audit import require
from junction_surface import Surface


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class LaneStudy:
    def __init__(self, m):
        with (m / "world.bin").open("rb") as f:
            nf, ne, nr = struct.unpack_from("<3I", f.read(128), 72)
            f.seek(128 + nf * 12 + ne * 8 + 4 * (nf % 2))
            data = np.fromfile(f, "<f8", count=6 * nr).reshape(-1, 6)
        self.starts = data[:, :3]
        self.span = np.linalg.norm(data[:, 3:5], axis=1)
        self.axis = data[:, 3:] / np.maximum(self.span[:, None], 1e-7)
        self.tree = cKDTree(data[:, :3] + 0.5 * data[:, 3:])

    def roadside(self, p):
        # Diagnostic only. A road-adjacent sliver must not be labelled an
        # inaccessible building. Check both flanks at the actual elevation.
        p = p[:: max(1, len(p) // 1024)]
        _, k = self.tree.query(p, k=32)
        v = p[:, None] - self.starts[k]
        u = self.axis[k]
        v -= u * np.clip((v[:, :, :2] * u[:, :, :2]).sum(axis=2), 0, self.span[k])[:, :, None]
        gap = np.linalg.norm(v[:, :, :2], axis=2)
        gap[np.abs(v[:, :, 2]) > 120.0] = np.inf
        i = gap.argmin(1)[:, None]
        dot = (np.take_along_axis(v, i[:, :, None], 1)[..., :2] * v[:, :, :2]).sum(2)
        other = dot < -0.5 * np.take_along_axis(gap, i, 1) * gap
        paired = np.min(np.where(other, gap, np.inf), 1)
        return float(np.mean(gap.min(1) < 850)), float(np.mean(paired < 1650))


def load_paths(site):
    for route in site["paths"]:
        for e in [route["stem"], *route["turns"]]:
            e["line"] = np.asarray(e["line"])
    return site["paths"]


def check(site, work, surface, hosts, reverse, lanes):
    key = site["id"]
    paths = load_paths(site)
    rows = np.fromfile(work / "regions" / f"{key}.dat", dtype=REGION)
    g = Region(rows)
    if key == 1:
        mask = np.load(work / "settlement.npy")
        g.cores = lambda _: [np.flatnonzero(mask)]
    core = g.cores(420)[0]
    grade, count = complexity(g.xyz[core])
    require((site["grade"], site["overlap"]) == (grade, count), "density mismatch")
    again = region_result(key, g, paths, grade, count)
    for field in [
        "cells",
        "entrances",
        "branches",
        "length",
        "covered",
        "baseCovered",
        "before",
        "after",
        "gaps",
    ]:
        require(site[field] == again[field], f"{key} stale {field}")
    memo, older = dict(hosts), {}
    checked, joined, angle, depth = 0, 0, 0.0, 0
    cuts = []
    levels = {}
    for j, r in enumerate(paths, 1):
        name = r["id"]
        require(name == f"B{j}" and 1 <= r["level"] <= grade, "bad parent order or density")
        arms = r["turns"]
        require(
            [(t["tip"], t.get("fork_side", t["direction"])) for t in arms]
            == [(e, d) for e in range(1 + int(r["through"])) for d in (-1, 1)],
            "missing turn",
        )
        for e in [r["stem"], *arms]:
            test = proof(surface, e["line"])
            require(test is not None, f"{key} {name} resweep")
            for fld in ["length", "radius", "clearance"]:
                require(abs(test[fld] - e[fld]) < 1.0, f"{key} {name} {fld}")
            require(test["faces"] == e["faces"], f"{key} {name} wrong corridor")
            checked += 2
        seam = seam_test(r["stem"], arms, memo, older, surface)
        require(seam is not None, f"{key} {name} join")
        joined += seam[0]
        angle = max(angle, seam[1])
        roots = []
        for tip in range(1 + int(r["through"])):
            pair = arms[2 * tip : 2 * tip + 2]
            first, second = [t["tie"] for t in pair]
            if first["host"] == second["host"]:
                require(first["station"] < second["station"], "wrong fork order")
            else:
                require(
                    all("edge" in t["tie"] for t in pair) and any("shared_node" in t for t in pair),
                    "unrelated parents",
                )
                for t in pair:
                    if "shared_node" not in t:
                        continue
                    for eid in [t["old_edge"], t["tie"]["edge"]]:
                        require(t["shared_node"] in reverse[eid][2], "unverified shared junction")
            parent = first["host"]
            # A pair can always move back along its parent towards the
            # parent's connected start. Record that chain as a reachability
            # certificate. All turns must also be usable in reverse.
            if parent in older:
                require(older[parent]["level"] <= r["level"], "future parent")
                roots.append(levels[parent] + 1)
            else:
                require(parent in hosts, "unknown entrance")
                roots.append(1)
            for arm in pair:
                tie = arm["tie"]
                cut = dict(
                    path=name,
                    tip=tip,
                    direction=arm["direction"],
                    host=tie["host"],
                    xyz=arm["line"][-1],
                    at=tie["station"],
                )
                if "edge" in tie:
                    eid = tie["edge"]
                    rev, L, _ = reverse[eid]
                    require(-0.01 <= tie["offset"] <= L + 0.01, "overshot primary")
                    cut.update(primary=[eid, rev], offsets=[tie["offset"], L - tie["offset"]])
                cuts.append(cut)
        levels[name] = roots[0]
        depth = max(depth, levels[name])
        memo[name] = Host(name, r["stem"]["line"], [])
        older[name] = r
    near, between = lanes.roadside(g.xyz[core])
    if paths:
        kind = "linked"
    elif near > 0.70 and between > 0.32:
        kind = "road"
    elif site["cells"] - site["baseCovered"] < 32:
        kind = "small"
    elif g.dist[core].max() < LEVELS[grade - 1][1]:
        kind = "local"
    else:
        kind = "gap"
    site.update(kind=kind, near=round(near, 3), between=round(between, 3))
    return dict(
        id=key,
        kind=kind,
        grade=grade,
        cells=len(core),
        cuts=cuts,
        max_depth=depth,
        checked=checked,
        joined=joined,
        angle=round(angle, 4),
    )


def cross_report(sites):
    # Cross-site collisions in XY are not graph edges. Flag unexpected same
    # level intersections rather than silently creating four-way junctions.
    lines = []
    items = []
    for s in sites:
        for r in s["paths"]:
            for part in [r["stem"], *r["turns"]]:
                lines.append(LineString(part["line"][:, :2]))
                items.append((s["id"], r["id"], part["line"]))
    tree = STRtree(lines)
    issues = []
    separated = 0
    for i, j in tree.query(lines, predicate="intersects").T:
        if i >= j or items[i][0] == items[j][0]:
            continue
        p = lines[i].intersection(lines[j]).representative_point()

        def level(k):
            q = items[k][2]
            return at(q, arc(q), lines[k].project(p))[2]

        if abs(level(i) - level(j)) >= 192.0:
            separated += 1
        else:
            issues.append([*items[i][:2], *items[j][:2], p.x, p.y])
    return issues, separated


def primary_crossings(sites, net):
    from stitch import clash

    e = net.edges
    keys = np.flatnonzero((e["kind"] < 3) & (e["start"] < e["end"]))
    origins = [net.line(i) for i in keys]
    tree = STRtree([LineString(p[:, :2]) for p in origins])
    for site in sites:
        for rec in site["paths"]:
            for part in [rec["stem"], *rec["turns"]]:
                p = part["line"]
                for k in tree.query(LineString(p[:, :2]), predicate="intersects"):
                    if clash(p, origins[k]):
                        raise ValueError(f"non-junction overlap {site['id']} {rec['id']} {keys[k]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("bundle", "tools", "work", "out"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    work = args.work
    args.out.mkdir(exist_ok=True, parents=True)
    folder = args.bundle / "map"
    net = StreetData(folder)
    index = net.edges
    by_pair = {(int(e["start"]), int(e["end"])): i for i, e in enumerate(index) if e["kind"] < 3}
    reverse = {}
    for (a, b), i in by_pair.items():
        rev = by_pair[b, a]
        require(
            np.allclose(net.line(i), net.line(rev)[::-1], atol=0.001, rtol=0.0),
            "primary reverse mismatch",
        )
        reverse[i] = (rev, arc(net.line(i))[-1], (a, b))
    hosts = {h.name: h for h in primary(net)}
    lanes = LaneStudy(folder)
    output = []
    checks = []
    region_ids = sorted(int(p.stem) for p in (work / "regions").glob("*.dat"))
    manifest = json.loads((args.bundle / "bundle.json").read_bytes())["files"]
    street = digest(folder / "streets.bin")
    require(street == manifest["map/streets.bin"]["sha256"], "primary changed")
    with Surface(args.tools / "sc_junction.dll", folder, net.meta["revision"]) as surface:
        for key in region_ids:
            filename = work / "combined" / f"{key}.json"
            site = json.loads(filename.read_bytes())
            checks.append(check(site, work, surface, hosts, reverse, lanes))
            output.append(site)
            if len(output) % 25 == 0:
                print("verified", len(output), flush=True)
    issues, separated = cross_report(output)
    print("intersections", len(issues), separated, issues[:5], flush=True)
    primary_crossings(output, net)
    require(
        len(output) == len(region_ids) and len({s["id"] for s in output}) == len(output), "missing survey"
    )
    require(not issues, "cross-region intersections")
    with (work / "regions.csv").open() as f:
        areas = list(csv.DictReader(f))
    require({int(s["id"]) for s in areas if int(s["deep"])} == set(region_ids), "missing region")
    totals = {
        k: sum(s[k] for s in output)
        for k in (
            "cells",
            "covered",
            "baseCovered",
            "curves",
            "branches",
            "through",
            "length",
            "narrow",
            "slow",
            "entrances",
        )
    }
    totals.update(
        components=len(areas),
        within=sum(int(row["cells"]) for row in areas if int(row["deep"]) == 0),
        sampled=(work / "distances.bin").stat().st_size // 8,
        reachable=int(np.isfinite(np.memmap(work / "distances.bin", "<f8", "r")).sum()),
        directions=sum(c["checked"] for c in checks),
        joined=sum(c["joined"] for c in checks),
        max_angle=max(c["angle"] for c in checks),
        max_depth=max(c["max_depth"] for c in checks),
        overpasses=separated,
        linked=sum(bool(s["paths"]) for s in output),
    )
    print("totals", totals)
    meta = dict(
        schema="silver-secondary/1", revision=net.meta["revision"], street_sha=street, totals=totals
    )
    write(args.out / "connections.json", dict(**meta, regions=checks))
    write(args.out / "secondary.json", dict(**meta, sites=output))
    with (args.out / "districts.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "编号",
                "密度",
                "分类",
                "通路",
                "一级接入口",
                "双向共线米",
                "采样点",
                "原10米内%",
                "新10米内%",
                "中心X",
                "中心Y",
                "低Z",
                "高Z",
            ]
        )
        for s in output:
            left, b, r, t = s["box"]
            writer.writerow(
                [
                    s["id"],
                    "中" if s["grade"] == 2 else "密",
                    s["kind"],
                    s["branches"],
                    s["entrances"],
                    s["length"] / 100,
                    s["cells"],
                    s["before"]["coverage"],
                    s["after"]["coverage"],
                    round((left + r) * 0.5),
                    round((b + t) * 0.5),
                    *s["heights"],
                ]
            )


if __name__ == "__main__":
    main()
