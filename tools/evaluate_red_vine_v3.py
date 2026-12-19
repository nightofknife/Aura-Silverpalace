"""Compare complete campaigns, matching the starting seed within each level.

The shortlist, learned risk gate and Monte Carlo settings are read from the
same checkpoint used by the UI. No scores are imputed for unplayed rounds.
"""

import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from time import monotonic

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint
from tools.train_red_vine_joint import simulate
from tools.refine_red_vine_joint import jobs_for


def metrics(stats, points):
    win = stats[:, 1].astype(bool)
    n, wins = len(stats), int(win.sum())
    p = wins / n
    z = 1.95996398454
    # Wilson interval for the individual binomial proportion.
    a = p + z * z / (2 * n)
    b = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    total = points[:, 0]
    return dict(
        games=n,
        wins=wins,
        rate=p,
        interval95=[max(0.0, (a - b) / (1 + z * z / n)), min(1.0, (a + b) / (1 + z * z / n))],
        score_mean=float(total.mean()),
        score_median=float(np.median(total)),
        score_p10=float(np.percentile(total, 10)),
        score_p90=float(np.percentile(total, 90)),
        best_hand_mean=float(points[:, 1].mean()),
        rounds_won=int(stats[:, 0].sum()),
        plays=int(stats[:, 2].sum()),
        discards=int(stats[:, 3].sum()),
        refreshes=int(stats[:, 5].sum()),
        swaps=int(stats[:, 10].sum()),
        seals=int(stats[:, 11].sum()),
        searches=int(stats[:, 13].sum()),
        changes=int(stats[:, 14].sum()),
        lost_on={str(r): int(n) for r, n in sorted(Counter(stats[~win, 12]).items())},
    )


def paired(left, right):
    # Seeds are paired at the start. Purchases/draws can diverge after that.
    diff = right[0][:, 1] - left[0][:, 1]
    se = diff.std(ddof=1) / np.sqrt(len(diff)) if len(diff) > 1 else None
    return dict(
        gained=int((diff == 1).sum()),
        lost=int((diff == -1).sum()),
        net_full_clears=int(diff.sum()),
        rate_delta=float(diff.mean()),
        paired_standard_error=None if se is None else float(se),
        score_mean_delta=float((right[1][:, 0] - left[1][:, 0]).mean()),
        score_median_delta=float(np.median(right[1][:, 0]) - np.median(left[1][:, 0])),
    )


def evaluate(path, jobs, workers, chunk, failed_path=None):
    # A long comparison may overlap with a new training checkpoint. Use
    # one immutable payload for all batches and for the reported digest.
    payload = path.read_bytes()
    model = joint.JointPolicy(BytesIO(payload))
    start = monotonic()
    stats, scores = [], []
    for pos in range(0, len(jobs), chunk):
        batch = jobs[pos : pos + chunk]
        s, p = simulate(batch, workers, BytesIO(payload))
        if model.packed is None:
            s[:, 13:15] = 0  # Legacy ABI reserves these for training counters.
        if not np.isfinite(p).all() or s[:, 15].any():
            raise RuntimeError("Invalid rollout")
        stats.append(s)
        scores.append(p)
        print(path.name, pos + len(batch), "/", len(jobs), round(monotonic() - start, 1), flush=True)
    s, p = np.concatenate(stats), np.concatenate(scores)
    if failed_path:
        lost = s[:, 1] == 0
        np.savetxt(
            failed_path,
            np.column_stack((jobs[lost], s[lost, 12])),
            delimiter=",",
            fmt="%d",
            header="level,seed,failed_round",
            comments="",
        )
    cfg = getattr(model, "search", None)
    summary = dict(
        version=model.version,
        sha256=sha256(payload).hexdigest(),
        gain=getattr(model, "gain", None),
        search=cfg.tolist() if cfg is not None else None,
        all=metrics(s, p),
        by_role={},
        by_level={},
    )
    for role in sorted(set(jobs[:, 0] // 100)):
        idx = jobs[:, 0] // 100 == role
        summary["by_role"][str(role)] = metrics(s[idx], p[idx])
    for level in sorted(set(jobs[:, 0])):
        idx = jobs[:, 0] == level
        if not np.array_equal(s[idx, 1].astype(bool), s[idx, 0] == len(joint.ROOMS[int(level)].targets)):
            raise RuntimeError(f"Incorrect full-clear indicator for {level}")
        summary["by_level"][str(level)] = metrics(s[idx], p[idx])
    return summary, (s, p)


def compare(model, baseline, levels, seed, runs, workers, chunk, out, failures=False):
    if (
        min(runs, workers, chunk) < 1
        or not levels
        or not set(levels) <= joint.ROOMS.keys()
        or len(set(levels)) != len(levels)
        or not 0 <= seed <= 2**31 - runs * len(levels)
    ):
        raise ValueError("Invalid evaluation parameters")
    jobs = jobs_for(levels, runs, seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    report = dict(
        levels=levels,
        seed=seed,
        runs=runs,
        criterion="all scheduled rounds won, including the optional final rounds",
    )
    pairs = []
    for label, path in (("baseline", baseline), ("model", model)):
        if path is not None:
            lost = out.with_suffix(f".{label}.csv") if failures else None
            summary, result = evaluate(path, jobs, workers, chunk, lost)
            pairs.append(result)
            report[label] = summary
    if len(pairs) == 2:
        report["paired"] = paired(*pairs)
        report["paired_by_role"] = {}
        for role in sorted({level // 100 for level in levels}):
            idx = jobs[:, 0] // 100 == role
            report["paired_by_role"][str(role)] = paired(*[(s[idx], p[idx]) for s, p in pairs])
        report["paired_by_level"] = {}
        for level in levels:
            idx = jobs[:, 0] == level
            report["paired_by_level"][str(level)] = paired(*[(s[idx], p[idx]) for s, p in pairs])
    out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=joint.MODEL)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--levels", type=int, nargs="+", default=sorted(joint.ROOMS))
    parser.add_argument("--seed", type=int, default=200000000)
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--chunk", type=int, default=500)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--failures", action="store_true")
    report = compare(**vars(parser.parse_args()))
    print(report["model"]["all"])
    if "paired" in report:
        print(report["paired"])


if __name__ == "__main__":
    main()
