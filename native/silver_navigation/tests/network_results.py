"""Compute balanced paired static route timings and geometric quality."""

from __future__ import annotations
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import statistics

import numpy as np
from network_bench import sha

NAMES = ["before", "after"]
GROUPS = [
    "short-simple",
    "short-complex",
    "medium-simple",
    "medium-complex",
    "long-simple",
    "long-complex",
]
LABELS = {
    "random": "建筑群随机",
    "field": "历史六段",
    "gaps": "待补区往返",
    "dev": "开发集",
    **dict(
        zip(
            GROUPS,
            ["短途 · 简单", "短途 · 复杂", "中程 · 简单", "中程 · 复杂", "长途 · 简单", "长途 · 复杂"],
        )
    ),
}
MODES = ["基础图", "直达", "主干复用", "区内通路", "全图回退"]


def turns(line, *, points=False):
    # Pure 2D curvature of the actual returned curve. No speed controls or
    # time integration. One station per ~70 cm, independent of knot density.
    a = np.array(line, dtype=float)[:, :2]
    s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(a, axis=0), axis=1))]
    n = max(1, int(np.ceil(s[-1] / 70.0)))
    d = s[-1] / n
    xy = np.array([np.interp(np.linspace(0, s[-1], n + 1), s, v) for v in a.T])
    heading = np.unwrap(np.arctan2(*np.diff(xy, axis=1)[::-1]))
    delta = np.abs(np.diff(heading))
    tight = delta > d * np.deg2rad(100.0) / 450.0
    if points:
        # Mark the sharpest station of each contiguous tight bend.
        limits = np.flatnonzero(np.diff(np.r_[False, tight, False])).reshape(-1, 2)
        return [np.round(xy[:, i + int(np.argmax(delta[i:j])) + 1], 2).tolist() for i, j in limits]
    reduced = delta > d * np.deg2rad(100.0) / 701.0
    return {
        "sharp_m": float(tight.sum() * d / 100.0),
        "curved_m": float(reduced.sum() * d / 100.0),
        "tight_runs": int(np.sum(tight & ~np.r_[False, tight[:-1]])) if n > 1 else 0,
    }


def measure(runs):
    item = runs[0]
    # Time is the median per request, quality comes from one deterministic output.
    check = {(r["status"], r["reason"], r.get("digest"), tuple(r["street"]["edge_ids"])) for r in runs}
    if len(check) != 1:
        raise ValueError(("non-deterministic result", item["id"]))
    out = {
        "status": item["status"],
        "reason": item["reason"],
        "ms": statistics.median(r["wall_s"] * 1000 for r in runs),
        "native_ms": statistics.median(r["stats"]["total_ms"] for r in runs),
        "high_ms": max(r["wall_s"] * 1000 for r in runs),
        "street": item["street"]["hit"],
        "expansions": item["stats"]["expansions"],
    }
    network = item["street"].get("network")
    if network:
        out["mode"] = network["mode"]
        for k in ("primary_cm", "secondary_cm", "link_cm", "cached_cm", "lead_cm", "tail_cm"):
            out[k[:-2] + "m"] = network[k] / 100.0
        for k in ("label_ms", "connector_ms", "graph_ms", "assemble_ms"):
            out[k] = statistics.median(r["street"]["network"][k] for r in runs)
        for k in ("expanded", "searches", "intervals", "labels_used", "fallback", "cached_edges"):
            out[k] = network[k]
    if item["status"] == "ok":
        m = item["metrics"]
        out.update(
            length_m=m["length_cm"] / 100.0,
            seconds=m["estimate_s"],
            radius_m=m["min_radius_cm"] / 100.0,
            margin_cm=m["margin_cm"],
            lane_m=m["lane_cm"] / 100.0,
            along_m=m["along_cm"] / 100.0,
            across_m=m["across_cm"] / 100.0,
            skew_m=m["skew_cm"] / 100.0,
            degrees=m["heading_change_deg"],
            slow_s=m["slow_seconds"],
            lane_s=m["lane_seconds"],
            samples=m["samples"],
            vertices=m["vertices"],
        )
        out.update(turns(item["line"]))
    return out


def timing(rows):
    values = [r["ms"] for r in rows]
    return dict(
        n=len(rows),
        ok=sum(r["status"] == "ok" for r in rows),
        sum_ms=sum(values),
        mean_ms=statistics.mean(values),
        median_ms=statistics.median(values),
        p95_ms=float(np.percentile(values, 95)),
        max_ms=max(values),
        native_median=statistics.median(r["native_ms"] for r in rows),
        street=sum(r["street"] for r in rows),
    )


def quality(rows):
    if not rows:
        return None
    out = {
        k: sum(r[k] for r in rows)
        for k in (
            "length_m",
            "seconds",
            "lane_m",
            "lane_s",
            "along_m",
            "across_m",
            "skew_m",
            "degrees",
            "slow_s",
            "sharp_m",
            "curved_m",
            "tight_runs",
        )
    }
    out.update(
        n=len(rows),
        min_margin_cm=min(r["margin_cm"] for r in rows),
        p10_margin_cm=float(np.percentile([r["margin_cm"] for r in rows], 10)),
        median_margin_cm=statistics.median(r["margin_cm"] for r in rows),
        below25=sum(r["margin_cm"] < 25.0 for r in rows),
        below55=sum(r["margin_cm"] < 55.0 for r in rows),
        median_radius_m=statistics.median(r["radius_m"] for r in rows),
        p10_radius_m=float(np.percentile([r["radius_m"] for r in rows], 10)),
        sharp=sum(r["sharp_m"] > 0.0 for r in rows),
        high_curvature_pct=out["curved_m"] / max(0.01, out["length_m"]) * 100.0,
        degrees_per_km=out["degrees"] / max(0.01, out["length_m"]) * 1000.0,
        across_pct=out["across_m"] / out["lane_m"] * 100.0 if out["lane_m"] else None,
    )
    return out


def summarize(rows):
    pair = [r for r in rows if r["before"]["status"] == r["after"]["status"] == "ok"]

    def collect(label):
        complete = [r[label] for r in rows]
        return dict(time=timing(complete), quality=quality([r[label] for r in pair]))

    result = {k: collect(k) for k in NAMES}
    old, new = [result[k]["time"] for k in NAMES]
    cur = [r["after"] for r in rows if r["after"]["status"] == "ok"]
    cache = {
        k: sum(r[k] for r in cur) for k in ("primary_m", "secondary_m", "link_m", "cached_m", "length_m")
    }
    cache["reused_pct"] = 100.0 * cache["cached_m"] / max(0.01, cache["length_m"])
    cache["hits"] = sum(r["mode"] == 2 for r in cur)
    cache["both_levels"] = sum(r["primary_m"] > 0 and r["secondary_m"] > 0 for r in cur)
    cache["sliding"] = sum(r["intervals"] > 0 for r in cur)
    cache["used_labels"] = sum(r["labels_used"] > 0 for r in cur)
    cache["modes"] = dict(Counter(MODES[r["after"]["mode"]] for r in rows))
    result.update(
        matched=len(pair),
        speedup=old["sum_ms"] / max(0.0001, new["sum_ms"]),
        faster=sum(r["after"]["ms"] < r["before"]["ms"] for r in rows),
        cache=cache,
        estimate_over_10pct=sum(r["after"]["seconds"] > 1.1 * r["before"]["seconds"] for r in pair),
        lane_plus_5m=sum(r["after"]["lane_m"] > 5 + r["before"]["lane_m"] for r in pair),
        shorter=sum(r["after"]["length_m"] < r["before"]["length_m"] - 0.01 for r in pair),
    )
    return result


def summary(requests, folder, dest):
    cases = json.loads(requests.read_bytes())
    rows = [{k: v for k, v in r.items()} for r in cases["cases"]]
    out = dict(
        seed=cases["seed"],
        requests_sha=sha(requests),
        revision=cases["revision"],
        layer_sha=cases["layer_sha"],
        street_sha=cases["street_sha"],
    )
    order = []
    for name in NAMES:
        files = sorted(folder.glob(name + "-*.json"), key=lambda p: int(p.stem.split("-")[1]))
        if not files:
            raise ValueError("missing timer data")
        logs = [json.loads(p.read_bytes()) for p in files]
        table = []
        for idx, f in enumerate(logs):
            sequence = [r["id"] for r in f["runs"]]
            if name == NAMES[0]:
                order.append(sequence)
            if (
                f["phase"] != idx
                or f["requests_sha"] != out["requests_sha"]
                or f["solver_sha"] != logs[0]["solver_sha"]
                or f["index_sha"] != logs[0]["index_sha"]
                or f["workers"] != 0
                or sequence != order[idx]
                or sorted(sequence) != sorted(r["id"] for r in rows)
            ):
                raise ValueError("inputs, order or version changed between rounds")
            table.append({r["id"]: r for r in f["runs"]})
        if len(table) != len(order):
            raise ValueError("unpaired timing rounds")
        out[name] = {
            "dll": logs[0]["solver_sha"],
            "index": logs[0]["index_sha"],
            "load_ms": [r["load_ms"] for r in logs],
            "warm_ms": [r["warmup_ms"] for r in logs],
            "round_totals_s": [sum(r["wall_s"] for r in f["runs"]) for f in logs],
        }
        for row in rows:
            row[name] = measure([r[row["id"]] for r in table])
    out["rounds"] = len(order)
    out["groups"] = {}
    for key in ["random", *GROUPS, "short", "medium", "long", "field", "gaps", "dev"]:
        chosen = [
            r
            for r in rows
            if key == r["suite"]
            or (r["suite"] == "random" and key in (r["group"], r["group"].split("-")[0]))
        ]
        if chosen:
            out["groups"][key] = summarize(chosen)
    out["blocks"] = len({site for r in rows if r["suite"] == "random" for site in r["blocks"]})
    out["failed"] = {k: [r["id"] for r in rows if r[k]["status"] != "ok"] for k in NAMES}
    out["rows"] = rows
    dest.mkdir(exist_ok=True, parents=True)
    (dest / "results.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8"
    )
    table = []
    for r in rows:
        a, b = [r["args"][k] for k in ["feet_cm", "goal_cm"]]
        row = dict(
            id=r["id"],
            suite=r["suite"],
            group=r["group"],
            blocks="/".join(map(str, r.get("blocks", []))),
            x0=a[0],
            y0=a[1],
            z0=a[2],
            x1=b[0],
            y1=b[1],
            z1=b[2],
            direct_m=r["direct_cm"] * 0.01,
        )
        for k in NAMES:
            for name, v in r[k].items():
                row[k + "_" + name] = v
        table.append(row)
    with (dest / "routes.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in table for k in r)))
        w.writeheader()
        w.writerows(table)
    for name, stats in out["groups"].items():
        print(
            name,
            stats["matched"],
            round(stats["speedup"], 2),
            "x",
            [
                (z["ok"], round(z["mean_ms"], 2), round(z["median_ms"], 2), round(z["p95_ms"], 2))
                for z in (stats[k]["time"] for k in NAMES)
            ],
        )
    print("failures", out["failed"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for k in ["requests", "folder", "dest"]:
        cli.add_argument(k, type=Path)
    args = cli.parse_args()
    summary(args.requests, args.folder, args.dest)
