"""Fit secondary joins jointly at block boundaries; preserve the R3.1 polylines."""

from pathlib import Path
import json
import argparse
import numpy as np
from shapely import LineString, STRtree
from audit_city import load_paths
from city import Region, REGION, region_result, seam_test, write
from curves import Host, primary, proof, cubic, horizontal, arc, at
from ground import StreetData
from junction_surface import Surface


def clash(p, q):
    a, b = LineString(p[:, :2]), LineString(q[:, :2])
    if not a.intersects(b):
        return False
    hit = a.intersection(b)
    for t in getattr(hit, "geoms", [hit]):
        if t.geom_type != "Point":
            t = t.representative_point()
        i, j = a.project(t), b.project(t)
        if min(i, a.length - i, j, b.length - j) < 0.3:
            continue
        z = at(p, arc(p), i)[2]
        if abs(z - at(q, arc(q), j)[2]) < 192.0:
            return True
    return False


def assemble(sites, net, surface, verbose=True):
    reference = {h.name: h for h in primary(net)}
    published = {}
    lines = []
    for k in np.flatnonzero((net.edges["kind"] < 3) & (net.edges["start"] < net.edges["end"])):
        lines.append((0, int(k), -1, dict(line=net.line(k))))
    for site in sites:
        key = site["id"]
        recs = load_paths(site)
        old = {r["id"]: r for r in recs}
        published[key] = (
            dict(reference, **{r["id"]: Host(r["id"], r["stem"]["line"], []) for r in recs}),
            old,
        )
        for r in recs:
            for j, part in enumerate([r["stem"], *r["turns"]]):
                lines.append((key, r["id"], j, part))
    geom = [LineString(obj["line"][:, :2]) for *_, obj in lines]
    tree = STRtree(geom)
    problems = []
    for i, j in tree.query(geom, predicate="intersects").T:
        if i <= j or lines[i][0] == lines[j][0]:
            continue
        if clash(lines[i][-1]["line"], lines[j][-1]["line"]):
            problems.append((int(i), int(j)))
    changed = set()
    edited = set()

    def variants(k):
        key, name, idx, part = lines[k]
        hosts, old = published[key]
        host = hosts[part["tie"]["host"]]
        s = part["tie"]["station"]
        sign = part["direction"]
        start = part["line"][0]
        u = horizontal(part["line"][1] - start)
        r = old[name]
        partner = r["turns"][(idx - 1) ^ 1]["tie"]["station"]
        for diff in [0, -130, -200, -275, -365, -460, -575, -700, 120, 230, 360, 510, 690, 840]:
            pos = s + sign * diff
            if not 6 < pos < host.length - 6 or (pos - partner) * sign < 102:
                continue
            b = host.pos(pos)
            v = host.direction(pos) * sign
            if (b - start) @ u < 18 or (b - start) @ v < 18:
                continue
            size = np.linalg.norm((b - start)[:2])
            t = np.linspace(0.0, 1.0, 1 + max(12, int(np.ceil(size / 12.0))))[:, None]
            for f, g in [
                (0.32, 0.27),
                (0.44, 0.32),
                (0.28, 0.5),
                (0.52, 0.24),
                (0.22, 0.3),
                (0.43, 0.48),
                (0.63, 0.2),
                (0.3, 0.18),
            ]:
                p = (
                    (1 - t) ** 3 * start
                    + 3 * t * (1 - t) ** 2 * (start + f * size * u)
                    + 3 * (1 - t) * t * t * (b - g * size * v)
                    + t**3 * b
                )
                obj = LineString(p[:, :2])
                if not obj.is_simple:
                    continue
                res = proof(surface, p)
                if not res:
                    continue
                record = dict(res, tie=host.tie(pos), direction=sign, tip=part["tip"])
                yield obj, record

    def fits(k, record):
        key, name, idx, part = lines[k]
        hosts, old = published[key]
        return seam_test(old[name]["stem"], [record], hosts, old, surface) is not None

    def solutions(k, skip):
        for obj, r in variants(k):
            if any(
                clash(r["line"], lines[z][-1]["line"])
                for z in set(map(int, tree.query(obj))) | edited
                if z not in skip
                and obj.envelope.intersects(LineString(lines[z][-1]["line"][:, :2]).envelope)
            ):
                continue
            if fits(k, r):
                yield r

    def pair_on_branch(k):
        # The mouth may be on the inside of a pre-baked R3.1 corner.
        # Join the outer turning arc first so neither arm has to cross it.
        key, name, idx, t = lines[k]
        if idx < 1 or "edge" not in t["tie"]:
            return False
        hosts, old = published[key]
        start = t["line"][0]
        u = horizontal(t["line"][1] - start)
        near = []
        for parent in reference.values():
            if np.min(np.linalg.norm(parent.p - start, axis=1)) > 1600:
                continue
            s = np.arange(15.0, parent.length - 5.0, 55.0)
            pts = parent.pos(s)
            good = np.linalg.norm(pts - start, axis=1)
            if len(good) and good.min() < 1320:
                near.append((good.min(), parent.name, parent, s, pts))
        pair = k - ((idx - 1) % 2)
        for _, _, parent, stations, points in sorted(near):
            skip = {pair, pair + 1}
            solutions = []
            for j in np.argsort(np.linalg.norm(points - start, axis=1)):
                pos = stations[j]
                b = points[j]
                span = np.linalg.norm((b - start)[:2])
                if span > 1500:
                    break
                if span < 180 or abs(start[2] - b[2]) > span * 0.5 or (b - start) @ u < 60:
                    continue
                v = parent.direction(pos)
                sign = -1 if (b - start) @ v < 0 else 1
                if abs((b - start) @ v) < 40 or u @ (sign * v) < -0.89:
                    continue
                if sum(t["direction"] == sign for t in solutions) > 4:
                    continue
                for gain in (0.76, 0.55, 0.94):
                    curve = cubic(start, b, u, v * sign, span * gain)
                    obj = LineString(curve[:, :2])
                    if not obj.is_simple:
                        continue
                    test = proof(surface, curve)
                    if not test:
                        continue
                    r = dict(test, tie=parent.tie(pos), direction=sign, tip=t["tip"])
                    around = set(tree.query(obj)) | edited
                    if any(clash(r["line"], lines[z][-1]["line"]) for z in around if z not in skip):
                        continue
                    if fits(k, r):
                        solutions.append(r)
                        break
            possible = [
                (a, b)
                for a in solutions
                for b in solutions
                if a["direction"] == -1
                and b["direction"] == 1
                and a["tie"]["station"] + 200 < b["tie"]["station"]
                and not clash(a["line"], b["line"])
            ]
            if possible:
                a, b = max(possible, key=lambda v: min(z["radius"] for z in v))
                lines[pair][-1].update(a)
                lines[pair + 1][-1].update(b)
                edited.update(skip)
                changed.add(key)
                return True
        return False

    def fork_arm(k, conflict):
        # If an existing junction forks immediately before the intended
        # street, the two approaches may have different outgoing hosts.
        # Only use the same physical fork, in the same heading, at the
        # first branch reached. No connector by proximity alone.
        key, name, idx, t = lines[k]
        if idx < 1 or "edge" not in t["tie"]:
            return False
        hosts, old = published[key]
        target = lines[conflict][1]
        orig = t["tie"]["edge"]

        def ends(e):
            return {int(net.edges[e][field]) for field in ("start", "end")}

        if not ends(orig) & ends(target):
            return False
        start = t["line"][0]
        u = horizontal(t["line"][1] - start)
        original = horizontal(t["line"][-1] - t["line"][-2])
        options = []
        for host in reference.values():
            if not any(e == target or ends(e) == ends(target) for e, _ in host.parts):
                continue
            s = np.arange(10.0, host.length - 5.0, 28.0)
            pos = host.pos(s)
            for ix in np.argsort(np.linalg.norm(pos - t["line"][-1], axis=1)):
                p = pos[ix]
                err = np.linalg.norm(p - t["line"][-1])
                if err > 720:
                    break
                v = host.direction(s[ix])
                sign = 1 if original @ v > 0 else -1
                v *= sign
                if original @ v < 0.78 or (p - start) @ u < 25 or (p - start) @ v < 15:
                    continue
                base = np.linalg.norm(p - start)
                for mult in (0.73, 0.57, 0.91, 0.41):
                    curve = cubic(start, p, u, v, base * mult)
                    obj = LineString(curve[:, :2])
                    if not obj.is_simple:
                        continue
                    test = proof(surface, curve)
                    if not test:
                        continue
                    record = dict(
                        test,
                        tie=host.tie(s[ix]),
                        direction=sign,
                        tip=t["tip"],
                        fork_side=t.get("fork_side", t["direction"]),
                        old_edge=orig,
                        shared_node=int(next(iter(ends(orig) & ends(target)))),
                    )
                    around = set(tree.query(obj)) | edited
                    if any(clash(record["line"], lines[z][-1]["line"]) for z in around if z != k):
                        continue
                    if fits(k, record):
                        options.append((min(480.0, test["radius"]) - 0.4 * err, record))
                        break
                if len(options) > 6:
                    break
        if not options:
            return False
        t.clear()
        t.update(max(options, key=lambda item: item[0])[1])
        edited.add(k)
        changed.add(key)
        return True

    for i, j in sorted(problems, key=lambda z: lines[z[1]][0] == 0):
        if not clash(lines[i][-1]["line"], lines[j][-1]["line"]):
            continue
        ok = False
        for k in (i, j):
            key, name, idx, part = lines[k]
            if idx <= 0:
                continue
            hosts, old = published[key]
            host = hosts[part["tie"]["host"]]
            s = part["tie"]["station"]
            r = old[name]
            line = part["line"]
            start = line[0]
            u = horizontal(line[1] - start)
            sign = part["direction"]
            partner = r["turns"][(idx - 1) ^ 1]["tie"]["station"]
            for diff in [
                sign * v
                for v in (-40, 40, -85, 85, -150, 150, -235, 235, -320, 320, -420, 420, -560, 560)
            ]:
                pos = s + diff
                if not 5 < pos < host.length - 5 or (pos - partner) * sign < 205:
                    continue
                b = host.pos(pos)
                v = host.direction(pos) * sign
                if (b - start) @ u < 45.0 or (b - start) @ v < 45.0:
                    continue
                length = np.linalg.norm((b - start)[:2]) * 0.72
                for gain in (1.0, 0.76, 1.26):
                    path = cubic(start, b, u, v, length * gain)
                    obj = LineString(path[:, :2])
                    if not obj.is_simple:
                        continue
                    test = proof(surface, path)
                    if not test or test["radius"] < min(370.0, part["radius"] * 0.80):
                        continue
                    record = dict(test, tie=host.tie(pos), direction=sign, tip=part["tip"])
                    near = set(map(int, tree.query(obj))) | edited
                    if any(clash(record["line"], lines[z][-1]["line"]) for z in near if z != k):
                        continue
                    if not seam_test(r["stem"], [record], hosts, old, surface):
                        continue
                    part.update(record)
                    edited.add(k)
                    changed.add(key)
                    ok = True
                    break
                if ok:
                    break
            if ok:
                break
        if not ok and lines[j][0] and lines[i][2] > 0 and lines[j][2] > 0:
            # Adjacent blocks can use opposite portions of the same curb.
            # Shorten both in one transaction: neither side alone may fit.
            left = list(solutions(i, {i, j}))
            right = list(solutions(j, {i, j}))
            options = [(a, b) for a in left for b in right if not clash(a["line"], b["line"])]
            if options:
                a, b = max(options, key=lambda pair: min(x["radius"] for x in pair))
                for k, part in [(i, a), (j, b)]:
                    lines[k][-1].update(part)
                    edited.add(k)
                    changed.add(lines[k][0])
                ok = True
        if not ok and lines[i][2] > 0:
            r = next(solutions(i, {i}), None)
            if r is not None:
                lines[i][-1].update(r)
                edited.add(i)
                changed.add(lines[i][0])
                ok = True
        if not ok and not lines[j][0]:
            ok = pair_on_branch(i)
            if not ok:
                ok = fork_arm(i, j)
    unresolved = [
        [*lines[i][:3], *lines[j][:3]]
        for i, j in problems
        if clash(lines[i][-1]["line"], lines[j][-1]["line"])
    ]
    if verbose:
        print("overlaps", len(problems), "refitted", len(edited), "residual", unresolved, flush=True)
    return changed, unresolved


def main():
    ap = argparse.ArgumentParser()
    for arg in ["bundle", "tools", "work"]:
        ap.add_argument(arg, type=Path)
    ap.add_argument("--base-only", action="store_true")
    args = ap.parse_args()
    work = args.work
    m = args.bundle / "map"
    net = StreetData(m)
    sites = []
    for file in sorted((work / "baked").glob("*.json")):
        other = work / "improved" / file.name
        source = other if not args.base_only and other.is_file() else file
        sites.append(json.loads(source.read_bytes()))
    sites.sort(key=lambda s: s["id"])
    with Surface(args.tools / "sc_junction.dll", m, net.meta["revision"]) as surface:
        changed, residual = assemble(sites, net, surface)
    folder = work / ("baseline-stitch" if args.base_only else "combined")
    folder.mkdir(exist_ok=True)
    for site in sites:
        k = site["id"]
        if k in changed:
            g = Region(np.fromfile(work / "regions" / f"{k}.dat", dtype=REGION))
            if k == 1:
                scope = np.flatnonzero(np.load(work / "settlement.npy"))
                g.cores = lambda _: [scope]
            site = region_result(k, g, site["paths"], site["grade"], site["overlap"])
        write(folder / f"{k}.json", site)
    write(work / "seams.json", dict(changed=sorted(changed), residual=residual))
    if residual:
        raise ValueError("unresolved non-junction overlaps")


if __name__ == "__main__":
    main()
