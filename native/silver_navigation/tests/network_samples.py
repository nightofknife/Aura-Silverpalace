"""Freeze stratified XYZ requests before invoking any planner. No route-dependent filtering."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import argparse
import hashlib
import json
import math
import sys

import numpy as np
from scipy.spatial import cKDTree
from scipy.ndimage import maximum_filter
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "experiments" / "blocks"))
from city import REGION  # noqa: E402


def draw(work, layer, buildings, seed, n):
    img = json.loads(buildings.with_suffix(".json").read_bytes())
    assert img["revision"] == layer["revision"]
    assert img["sha256"] == hashlib.sha256(buildings.read_bytes()).hexdigest()
    left, _, _, top = img["box"]
    d = img["cell_cm"]
    # Require a nearby building projection; it is never a walkability test.
    near = maximum_filter(
        (np.asarray(Image.open(buildings)) > 0).astype("u1"), size=2 * int(1500 / d) + 1
    )
    rng = np.random.default_rng(seed)
    rows = {}
    ordinary = []
    multi = []
    for site in sorted(layer["sites"], key=lambda s: s["id"]):
        if site["kind"] not in ("linked", "gap") or (site["kind"] == "linked" and site["cells"] < 1500):
            continue
        key = site["id"]
        pts = np.fromfile(work / "regions" / f"{key}.dat", dtype=REGION)
        ok = (pts["base"] >= 1000) & (pts["room"] >= 55.0)
        if key == 1:
            ok &= np.load(work / "settlement.npy")
        x = np.rint((pts["p"][:, 0] - left) / d).astype(int)
        y = np.rint((top - pts["p"][:, 1]) / d).astype(int)
        ok &= near[y, x] > 0
        if site["kind"] == "gap":
            rows[key] = (pts, None, None)
            continue
        ids = np.flatnonzero(ok)
        if len(ids) < 100:
            continue
        if len(ids) > 6000:
            ids = rng.choice(ids, 6000, replace=False)
        rows[key] = (pts, ids, None)
        (multi if site["grade"] == 3 else ordinary).append(key)

    def clear(k, a, b):
        pts, ids, tree = rows[k]
        if tree is None:
            tree = cKDTree(pts["p"])
            rows[k] = (pts, ids, tree)
        line = np.linspace(a, b, int(math.dist(a, b) / 40) + 2)
        return np.max(tree.query(line)[0]) < 72

    used = set()

    def candidate(group, lo, hi, complex_case):
        for _ in range(10000):
            akey = int(rng.choice(multi if complex_case else ordinary))
            bkey = (
                akey
                if group == "short" or (group == "medium" and rng.random() < 0.65)
                else int(rng.choice(ordinary + multi if complex_case else ordinary))
            )
            if group == "long" and akey == bkey:
                continue
            a, ai, _ = rows[akey]
            b, bi, _ = rows[bkey]
            i = int(rng.choice(ai))
            first = a[i]["p"]
            delta = b["p"][bi] - first
            length = np.linalg.norm(delta[:, :2], axis=1)
            keep = (length >= lo) & (length < hi)
            if not complex_case:
                keep &= (np.abs(delta[:, 2]) <= {"short": 90, "medium": 220, "long": 550}[group]) & (
                    b["room"][bi] >= 115
                )
                if a["room"][i] < 115:
                    continue
            if not np.any(keep):
                continue
            j = int(rng.choice(bi[keep]))
            last = b["p"][j]
            if tuple(first) in used or tuple(last) in used:
                continue
            dz = abs(first[2] - last[2])
            if group == "short":
                if complex_case and dz < 120 and clear(akey, first, last):
                    continue
                if not complex_case and not clear(akey, first, last):
                    continue
            if complex_case and group != "short" and dz < 280 and min(a["room"][i], b["room"][j]) >= 110:
                continue
            used.update((tuple(first), tuple(last)))
            return dict(
                group=group + "-" + ("complex" if complex_case else "simple"),
                blocks=[akey, bkey],
                margin=[round(a["room"][i], 2), round(b["room"][j], 2)],
                args=dict(
                    feet_cm=first.tolist(),
                    goal_cm=last.tolist(),
                    camera_yaw=round(rng.uniform(-180, 180), 3),
                ),
            )
        raise ValueError("cannot draw requested group")

    out = []
    for group, lo, hi in [("short", 500, 2800), ("medium", 4000, 18000), ("long", 30000, 120000)]:
        for complexity in (False, True):
            for i in range(n + 6):
                out.append(
                    dict(suite="dev" if i < 6 else "random", **candidate(group, lo, hi, complexity))
                )
    for s in layer["sites"]:
        if s["kind"] != "gap":
            continue
        key = s["id"]
        cell = rows[key][0]
        deep = cell["p"][np.argmax(cell["base"] + 0.45 * np.minimum(cell["room"], 110))]
        main = cell["p"][(cell["base"] == 0) & (cell["room"] >= 40)]
        if not len(main):
            main = cell["p"][cell["base"] == 0]
        curb = main[np.argmin(np.linalg.norm(main - deep, axis=1))]
        for a, b in [(deep, curb), (curb, deep)]:
            out.append(
                dict(
                    suite="gaps",
                    group="gap-" + str(key),
                    blocks=[key, key],
                    args=dict(feet_cm=a.tolist(), goal_cm=b.tolist()),
                )
            )
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ("work", "layer", "buildings", "output"):
        ap.add_argument(field, type=Path)
    ap.add_argument("--seed", type=int, default=20261231)
    ap.add_argument("--n", type=int, default=24)
    a = ap.parse_args()
    layer = json.loads(a.layer.read_bytes())
    original = json.loads((HERE / "cases.json").read_bytes())
    assert original["revision"] == layer["revision"] and len(original["field"]) == 6
    rows = [dict(suite="field", group="field", args=k["args"]) for k in original["field"]]
    rows += draw(a.work, layer, a.buildings, a.seed, a.n)
    for j, r in enumerate(rows):
        r["id"] = j + 1
        r["direct_cm"] = round(math.dist(r["args"]["feet_cm"][:2], r["args"]["goal_cm"][:2]), 3)
    result = dict(
        seed=a.seed,
        revision=layer["revision"],
        street_sha=layer["street_sha"],
        layer_sha=hashlib.sha256(a.layer.read_bytes()).hexdigest(),
        warmup=original["warmup"],
        cases=rows,
    )
    a.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8")
    print(Counter(r["suite"] for r in rows), hashlib.sha256(a.output.read_bytes()).hexdigest())
