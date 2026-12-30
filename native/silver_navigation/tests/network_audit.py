"""Independent, offline checks on published route geometry. No locomotion model."""

from __future__ import annotations
import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
import sys
import numpy as np

HERE = Path(__file__).resolve().parent
for folder in ("tools", "experiments"):
    sys.path.insert(0, str(HERE.parent / folder))
from junction_surface import Surface  # noqa: E402
from network_data import NetworkData  # noqa: E402


def check(value, reason):
    if not value:
        raise ValueError(reason)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_network(g):
    e = g.edges

    # Prove that each landmark obeys the triangle inequality against the
    # exact directed span pricing in the query, also in reverse.
    def sq(x):
        return np.maximum(0.0, x) ** 2

    price = (
        701 * e["seconds"]
        + 0.25 * np.maximum(0.0, 701 * e["seconds"] - e["length"])
        + 701 * (0.0034 * np.rad2deg(e["rotation"]) + 1.65 * sq(1.0 - e["room"] / 63.0))
        + 0.88 * e["road"]
        + 1.7 * e["skew"]
        + 0.70 * (e["lane"] - e["across"])
        + 4.0 * e["along"]
        + e["terrain"]
        + 940 * sq(1.0 - e["room"] / 60.0)
        + e["length"] * (0.48 * sq(1.0 - e["room"] / 112.0) + 4.8 * sq(1.0 - e["room"] / 73.0))
    )
    check(
        np.all(np.abs(price - 701 * e["price"]) < 0.0001), "cached cost differs from declared weighting"
    )
    check(np.all(price + 0.0001 >= e["length"]), "invalid edge cost")
    delta = np.abs(g.potentials[e["start"]].astype(np.int64) - g.potentials[e["end"]].astype(np.int64))
    check(np.all(delta <= price[:, None] + 0.0001), "overestimating landmark")
    check((g.potentials == 0).any(axis=0).all(), "missing landmark")
    # Independent fixed-point check from the baked turn list. Travel toward
    # the backbone and travel from it need different states on blind spurs.
    starts = np.repeat(np.arange(len(e)), np.diff(g.turn_index).astype(np.int64))
    check(np.all(e["end"][starts] == e["start"][g.turns]), "wrong turn end")
    check(np.all(e["start"][starts] != e["end"][g.turns]), "forced U turn")
    angles = np.abs((e["exit"][starts] - e["entry"][g.turns] + math.pi) % (2 * math.pi) - math.pi)
    check(np.max(angles) <= math.radians(12.00001), "turn discontinuity")
    for bit, src, dst in ((1, starts, g.turns), (2, g.turns, starts)):
        mask = e["kind"] <= 2
        while True:
            before = mask.sum()
            mask[dst[mask[src]]] = True
            if mask.sum() == before:
                break
        check(np.array_equal(mask, (g.reach & bit) != 0), "wrong directional reachability")
    counters = np.diff(g.lookup).reshape((2, -1))
    check(np.max(counters) <= g.alternatives, "wrong label count")
    return dict(
        nodes=len(g.nodes),
        oriented_edges=len(e),
        legal_turns=len(g.turns),
        crossings=len(np.unique(e["source"][e["kind"] == 3])) // 2,
        links=int(np.count_nonzero(e["kind"] == 6) // 2),
        branches=g.branches,
        layer_sha=g.layer,
        landmarks=g.potentials.shape[1],
        bounds_checked=int(delta.size),
        max_seam_deg=float(np.max(angles) * 180 / math.pi),
        directed_access=np.bincount(g.reach, minlength=4).tolist(),
        labels=len(g.access),
        labels_per_face=[np.bincount(q).tolist() for q in counters],
    )


def cached(g, row):
    info = row["street"]
    n = info.get("network")
    if not n:
        return {}
    seq = info["edge_ids"]
    check(bool(seq) == bool(info["hit"]) == (n["mode"] == 2), "wrong route mode")
    check(len(seq) == n["cached_edges"], "edge count mismatch")
    if not seq:
        check(n["cached_cm"] == 0, "free geometry charged to street reuse")
        return {}
    line = np.array(row["line"])
    stations = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(line[:, :2], axis=0), axis=1))]
    start = int(np.argmin(np.abs(stations - n["lead_cm"])))
    check(abs(stations[start] - n["lead_cm"]) <= 0.001, "lead mismatch")
    pos = start
    visits = set()
    totals = [0.0, 0.0, 0.0]
    for k, index in enumerate(seq):
        e = g.edges[index]
        check(e["start"] not in visits, "cycle")
        visits.add(e["start"])
        if k:
            check(index in g.next(seq[k - 1]), "unapproved turn")
        pts = g.line(index)
        check(pos + len(pts) <= len(line), "arc extends past line")
        check(np.max(np.abs(line[pos : pos + len(pts)] - pts)) < 0.001, "cached XYZ changed")
        pos += len(pts) - 1
        group = 0 if e["kind"] <= 3 else (2 if e["kind"] == 6 else 1)
        totals[group] += e["length"]
    check(g.edges[seq[-1]]["end"] not in visits, "closed cycle")
    for total, key in zip(totals, ["primary_cm", "secondary_cm", "link_cm"]):
        check(abs(total - n[key]) < 0.001, key + " mismatch")
    check(abs(sum(totals) - n["cached_cm"]) < 0.001, "cache sum")
    check(abs(stations[-1] - stations[pos] - n["tail_cm"]) < 0.001, "tail mismatch")
    check(
        abs(n["lead_cm"] + n["cached_cm"] + n["tail_cm"] - row["metrics"]["length_cm"]) < 0.001,
        "length partition",
    )
    return dict(first=start, last=pos, cached_points=pos - start + 1)


def audit_routes(g, nav, requests, data):
    rows = json.loads(data.read_bytes())
    tokens = collections.Counter()
    output = []
    for r in rows["runs"]:
        item = dict(id=r["id"], suite=r["suite"], status=r["status"])
        if r["status"] != "ok":
            item["reason"] = r["reason"]
            tokens["no_output"] += 1
            output.append(item)
            continue
        args = requests[r["id"]]["args"]
        line = r["line"]
        yaw = args.get("camera_yaw")
        if yaw is None:
            a, b = args["feet_cm"], args["goal_cm"]
            yaw = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
        try:
            item.update(cached(g, r))
            proof = nav.curve(line, yaw)
            check(proof is not None, "independent surface rejection")
            check(proof["corridor"] == r["corridor"], "corridor mismatch")
            for k in [
                "length_cm",
                "margin_cm",
                "lane_cm",
                "skew_cm",
                "along_cm",
                "across_cm",
                "terrain_cost_cm",
                "min_radius_cm",
                "heading_change_deg",
                "estimate_s",
                "slow_seconds",
                "lane_seconds",
            ]:
                check(abs(proof["metrics"][k] - r["metrics"][k]) < 0.01, "metric mismatch " + k)
            w = proof["walk"]
            # Distinguish bit-exact Z matches from sub-centimetre differences
            # at vertices. Never hide a change in an intermediate floor span.
            digest = hashlib.sha256(
                json.dumps([w["points"], w["heights"], proof["corridor"]]).encode()
            ).hexdigest()
            item["bit_exact"] = digest == r["digest"]
            if not item["bit_exact"]:
                check(np.max(np.abs(np.asarray(w["points"]) - line)) < 0.001, "ground height delta")
                check(r.get("z_digest") == z_digest(w["heights"]), "height array mismatch")
            tokens["ok"] += 1
            tokens["bit_exact"] += int(item["bit_exact"])
            tokens["corridor_faces"] += len(proof["corridor"])
            tokens["samples"] += int(proof["metrics"]["samples"])
            tokens["cached_points"] += item.get("cached_points", 0)
        except (ValueError, IndexError, RuntimeError, AssertionError) as e:
            item["error"] = str(e)
            tokens["failed"] += 1
        output.append(item)
    return dict(source=data.name, sha256=sha(data), totals=dict(tokens), checks=output)


def z_digest(samples):
    raw = [round(v * 1000) for row in samples for v in row]
    return hashlib.sha256(np.asarray(raw, dtype="<i8").tobytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["map", "reference_map", "junction_dll", "requests", "report"]:
        parser.add_argument(name, type=Path)
    parser.add_argument("data", nargs="+", type=Path)
    p = parser.parse_args()
    g = NetworkData(p.map)
    req = json.loads(p.requests.read_bytes())
    check(g.layer == req["layer_sha"], "secondary input changed")
    for name in ["world.bin", "graph.bin", "streets.bin"]:
        check(sha(p.map / name) == sha(p.reference_map / name), name + " differs from the reference")
    out = dict(network=check_network(g), routes=[])
    requests = {r["id"]: r for r in req["cases"]}
    print(out["network"], flush=True)
    with Surface(p.junction_dll, p.reference_map, req["revision"]) as nav:
        for file in p.data:
            row = audit_routes(g, nav, requests, file)
            print(
                row["source"], row["totals"], [i for i in row["checks"] if "error" in i][:6], flush=True
            )
            out["routes"].append(row)
    p.report.write_text(json.dumps(out, indent=2), encoding="utf-8")
    if any(x["totals"].get("failed") for x in out["routes"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
