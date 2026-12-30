"""Compile R3.1 and the audited secondary layer into shared 3D street sockets.

Only graph identity and signed arc length create a junction. XY coincidence
is never a join. The native baker reconstructs both directed ground proofs.
"""

from __future__ import annotations

from argparse import ArgumentParser
from collections import defaultdict
from pathlib import Path
import hashlib
import json
import math
import struct
import numpy as np

from street_data import StreetData


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def metric(p):
    return np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(p[:, :2], axis=0), axis=1))]


def topology(folder, layer_path, out):
    net = StreetData(folder)
    layer = json.loads(layer_path.read_bytes())
    contact = json.loads(layer_path.with_name("connections.json").read_bytes())
    require(
        layer["schema"] == "silver-secondary/1"
        and layer["revision"] == net.meta["revision"]
        and layer["street_sha"] == sha(folder / "streets.bin"),
        "wrong primary input for secondary layer",
    )
    for k in ("schema", "revision", "street_sha", "totals"):
        require(layer[k] == contact[k], "mismatched secondary contact " + k)
    with (folder / "streets.bin").open("rb") as f:
        street_hash = struct.unpack_from("<Q", f.read(96), 56)[0]
    summary = json.loads((folder / "street-summary.json").read_bytes())
    points = list(net.nodes["p"][: summary["streets"]].copy())

    def node(p):
        points.append(np.asarray(p, dtype=float))
        return len(points) - 1

    def records():
        for s in layer["sites"]:
            for j, r in enumerate(s["paths"], 1):
                require(r["id"] == "B" + str(j), "unordered branch identifier")
                yield s, j, r

    stream = []
    cuts = defaultdict(list)
    primary = {}
    cross = []
    # Every column stores an undirected physical path. The two directional
    # street IDs are retained to map a route back to the inspection layer.
    by_pair = {(int(a["start"]), int(a["end"])): i for i, a in enumerate(net.edges) if a["kind"] <= 3}
    for (a, b), i in by_pair.items():
        if a >= b:
            continue
        j = by_pair[b, a]
        kind = int(net.edges[i]["kind"])
        require(max(a, b) < len(points) and int(net.edges[j]["kind"]) == kind, "unpaired primary street")
        if kind == 3:
            cross.append((a, b, i, j))
            continue
        p = net.line(i)
        require(np.array_equal(p, net.line(j)[::-1]), "asymmetric primary geometry")
        pos = metric(p)
        key = ("p", i)
        primary[i] = (key, False, pos[-1])
        primary[j] = (key, True, pos[-1])
        stream.append((key, a, b, kind, i, j, 0, 0, p, pos))
    branches = {}
    proofs = {s["id"]: s for s in contact["regions"]}
    for site in layer["sites"]:
        require(proofs[site["id"]]["checked"] == 2 * site["curves"], "missing secondary proofs")
    index = {}
    for region, record in proofs.items():
        for c in record["cuts"]:
            index[(region, c["path"], c["tip"], c["host"], c["direction"], round(c["at"], 4))] = c
    for s, j, r in records():
        key = (s["id"], r["id"])
        p = np.asarray(r["stem"]["line"], dtype=float)
        a, b = node(p[0]), node(p[-1])
        branches[key] = (a, b)
        stream.append((key, a, b, s["grade"] + 2, j, j, s["id"], 0, p, metric(p)))
        for k, t in enumerate(r["turns"], 1):
            tie = t["tie"]
            c = index.pop(
                (s["id"], r["id"], t["tip"], tie["host"], t["direction"], round(tie["station"], 4))
            )
            q = np.asarray(t["line"], dtype=float)
            first = (a, b)[t["tip"]]
            require(
                np.linalg.norm(points[first] - q[0]) < 1.0 and np.linalg.norm(q[-1] - c["xyz"]) < 0.01,
                "displaced turn",
            )
            if "edge" in tie:
                h, back, total = primary[tie["edge"]]
                at = total - tie["offset"] if back else tie["offset"]
                require(
                    c["primary"][0] == tie["edge"] and abs(c["offsets"][0] - tie["offset"]) < 0.01,
                    "invalid contact index",
                )
            else:
                h = (s["id"], tie["host"])
                require(h in branches and h != key, "missing parent")
                at = tie["station"]
            last = node(q[-1])
            cuts[h].append((at, last))
            stream.append(
                ((s["id"], r["id"], k), first, last, s["grade"] + 2, j, j, s["id"], k, q, metric(q))
            )
    require(not index, "unconsumed contact")
    alias = {}
    divided = []
    for key, a, b, kind, i, j, region, arm, p, s in stream:
        major = [(0.0, a)]
        for at, v in sorted(cuts.pop(key, [])):
            require(-0.03 <= at <= s[-1] + 0.03, "out-of-bounds street split")
            q = np.array([np.interp(at, s, c) for c in p.T])
            require(
                np.linalg.norm(q[:2] - points[v][:2]) < 0.2 and abs(q[2] - points[v][2]) < 45.0,
                "cut leaves host",
            )
            if at - major[-1][0] < 0.15:
                alias[v] = major[-1][1]
            elif s[-1] - at < 0.15:
                alias[v] = b
            else:
                major.append((at, v))
        major.append((s[-1], b))
        for (lo, u), (hi, v) in zip(major, major[1:]):
            # Retain original curve knots as sockets. Long straight chords
            # are subdivided with the same XY and snapped to detail Z in C++.
            subdivisions = max(1, int(math.ceil((hi - lo) / 525.0)))
            inner = []
            for k in range(1, subdivisions):
                station = lo + (hi - lo) * k / subdivisions
                upper = np.searchsorted(s, station)
                r = upper if abs(s[upper] - station) < abs(s[upper - 1] - station) else upper - 1
                if abs(s[r] - station) < 55:
                    station = s[r]
                point = np.array([np.interp(station, s, c) for c in p.T])
                inner.append((station, node(point)))
            rows = [(lo, u), *inner, (hi, v)]
            for (begin_at, start), (end_at, end) in zip(rows, rows[1:]):
                knots = p[
                    np.searchsorted(s, begin_at + 0.025, "right") : np.searchsorted(
                        s, end_at - 0.025, "left"
                    )
                ]
                divided.append((start, end, kind, i, j, region, arm, knots))
    require(not cuts, "orphan cuts")
    ids = {}

    def canonical(k):
        while k in alias:
            k = alias[k]
        return ids.setdefault(k, len(ids))

    result = bytearray()
    for a, b, kind, i, j, region, arm, knots in divided:
        x, y = canonical(a), canonical(b)
        require(x != y, "zero interval")
        result += struct.pack("<8I", x, y, kind, i, j, region, arm, len(knots))
        result += knots.astype("<f8").tobytes()
    for a, b, i, j in cross:
        result += struct.pack("<4I", canonical(a), canonical(b), i, j)
    require(len(ids) + len(alias) == len(points), "unlinked socket")
    header = struct.pack(
        "<8sQ32s4I",
        b"SCLINK01",
        street_hash,
        bytes.fromhex(sha(layer_path)),
        len(ids),
        len(divided),
        len(cross),
        len(branches),
    )
    out.write_bytes(header + np.asarray([points[k] for k in ids], dtype="<f8").tobytes() + result)
    print(
        "sockets",
        len(ids),
        "intervals",
        len(divided),
        "crossings",
        len(cross),
        "branches",
        len(branches),
        "ties",
        len(alias),
        "input",
        sha(out),
    )


if __name__ == "__main__":
    ap = ArgumentParser(description=__doc__)
    for name in ("map", "layer", "output"):
        ap.add_argument(name, type=Path)
    args = ap.parse_args()
    topology(args.map, args.layer, args.output)
