"""Paired full-run optimization of card play and buying in the single V3 policy."""

import argparse
from pathlib import Path
import sys
import json
from time import monotonic

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.train_red_vine_strategy import batch, SIZE
from tools.refine_red_vine_joint import jobs_for
from plans.silver_city.src.services.red_vine import joint


# Perturb the draw, retained-card, growth and visible finish features. The
# scales are in the dense card evaluator's units, before attention reranking.
WIDTH = np.array(
    [
        0.05,
        0.36,
        0.12,
        0.09,
        0.05,
        0.11,
        0.08,
        0.09,
        0.012,
        0.05,
        0.06,
        0.09,
        0.018,
        0.12,
        0.06,
        0.05,
        0.12,
        0.1,
        0.13,
        0.22,
        0.07,
        0.2,
        0.25,
        0.009,
    ]
)

# Linear action readout and the inventory cost features. These are mutation
# scales for paired exploration, never assigned to the exported policy.
READOUT_SCALE = np.array(
    [
        0.08,
        0.028,
        0.065,
        0.14,
        0.52,
        0.15,
        0.16,
        0.32,
        0.055,
        0.05,
        0.08,
        0.26,
        0.36,
        0.06,
        0.11,
        0.3,
        0.22,
        0.22,
        0.15,
        0.15,
        0.1,
        0.13,
        0.15,
        0.15,
        0.17,
        0.22,
        0.26,
        0.10,
        0.13,
        0.13,
        0.15,
        0.21,
        0.36,
        0.32,
        0.36,
        0.45,
        0.50,
        0.42,
    ]
)
LEVELS = [108, 201, 201, 202, 202, 203, 203, 203, 203, 303, 403, 503, 603]
SHORT_LEVELS = [201, 202, 202, 203, 203, 203, 203, 203]


def evaluate(net, weights, jobs, workers, finish=False):
    stats, _, score = batch(net, weights, jobs, workers)
    won = stats[:, 1].astype(float)
    # Win first. A small log-score term is robust to a single huge hand.
    utility = won + 0.009 * np.log1p(score[:, 0]) - 0.00035 * stats[:, 2]
    if finish:
        # Compare completed runs first, then log score. This objective is
        # used only in training. Inference has no special final-hand branch.
        utility = won + (np.log1p(score[:, 0]) + np.log1p(score[:, 2])) / (100 * len(jobs))
    return (
        float(utility.mean()),
        int(won.sum()),
        int(np.median(score[:, 0])),
        round(float(stats[:, 2].mean()), 2),
    )


def economy_features():
    """Tune economic opportunity cost, current and future risk, and item timing."""
    # meta[1:3] is current and near-future strength, [7] is the opening,
    # [15] is a late deficit. Family rows are shared by all six opponents.
    changes = {
        32: 0.27,
        33: 0.32,
        34: 0.32,
        36: 0.13,
        37: 0.28,
        92: 0.35,
        112: 0.35,
        132: 0.36,
        152: 0.36,
        183: 0.38,
        184: 0.32,
        185: 0.35,
        215: 0.9,
        217: 1.0,
        223: 0.9,
        224: 0.8,
        235: 1.0,
        242: 1.4,
        243: 0.8,
        251: 0.9,
        255: 0.75,
        261: 0.9,
        273: 0.8,
        285: 0.8,
        2310: 0.41,
        2311: 0.39,
        2435: 0.37,
        2571: 0.38,
        2573: 0.6,
        2574: 0.5,
    }
    for family in (0, 1, 2, 4):
        for meta in (1, 2, 7, 15):
            changes[2048 + 16 * family + meta] = 0.52
    return np.array(list(changes)), np.array(list(changes.values()))


def train(args):
    policy = joint.JointPolicy(args.base)
    if policy.packed is None:
        raise ValueError("Need a V3 policy")
    with np.load(args.base, allow_pickle=False) as data:
        base = dict(data)
    base.pop("search", None)
    weights = np.zeros(SIZE, np.float32)
    weights[: len(base["strategy"])] = base["strategy"]
    indices, spread = np.arange(3300, 3324), WIDTH.copy()
    levels = LEVELS
    if args.economy:
        indices, spread = economy_features()
    if args.readout:
        indices = np.arange(552, 590)
        spread = READOUT_SCALE
    if args.order:
        indices = np.arange(4070, 4075)
        spread = np.array([2.0, 4.0, 0.12, 2.0, 2.0])
    if args.finish:
        levels = sorted(joint.ROOMS)
        indices = 552 + np.array([7, 11, 12, 15, 22, 23, 30, 31])
        spread = np.array([0.25, 0.55, 0.38, 0.55, 0.22, 0.21, 0.35, 0.38])
    if args.short_turns:
        levels = SHORT_LEVELS
        indices = np.arange(500, 552)
        spread = np.array(
            [0.38, 0.75, 0.52, 0.65, 0.75, 0.55, 0.45, 0.55] * 5
            + [0.52, 0.80, 0.70, 0.58, 0.88, 0.55, 0.72, 0.63, 0.78, 0.72, 0.75, 0.54]
        )
    center = weights[indices].astype(float)
    start = monotonic()
    rng = np.random.default_rng(args.seed)
    initial = center.copy()
    test = jobs_for(levels, args.dev_runs, args.dev_seed)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "history.jsonl").open("x", encoding="utf8") as history:
        (args.out / "config.json").write_text(
            json.dumps(vars(args), default=str, indent=2), encoding="utf8"
        )
        for step in range(args.steps + 1):
            if step:
                scale = 1.0 - 0.72 * step / args.steps
                jobs = jobs_for(levels, args.runs, args.seed + (step - 1) * args.runs * len(levels))
                noise = rng.standard_normal((args.pairs, len(center)))
                candidates = center + np.vstack([noise, -noise]) * spread * scale
                candidates = np.clip(candidates, initial - 3 * spread, initial + 3 * spread)
                scored = []
                for x in candidates:
                    weights[indices] = x
                    scored.append(evaluate(policy.net, weights, jobs, args.workers, args.finish)[0])
                order = np.argsort(-np.array(scored), kind="stable")
                elite = order[: max(2, args.pairs // 2)]
                if np.ptp(scored) > 1.0e-6:
                    center = 0.52 * center + 0.48 * candidates[elite].mean(0)
            if step % args.check == 0 or step == args.steps:
                weights[indices] = center
                value, wins, median, plays = evaluate(
                    policy.net, weights, test, args.workers, args.finish
                )
                entry = dict(
                    step=step,
                    seconds=round(monotonic() - start, 2),
                    utility=value,
                    wins=wins,
                    games=len(test),
                    median=median,
                    plays=plays,
                    center=center.tolist(),
                )
                print(step, entry["seconds"], wins, len(test), median, plays, flush=True)
                print(json.dumps(entry), file=history, flush=True)
                np.savez_compressed(args.out / f"step{step}.npz", **dict(base, strategy=weights[:4096]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, default=12)
    p.add_argument("--steps", type=int, default=60)
    p.add_argument("--pairs", type=int, default=8)
    p.add_argument("--runs", type=int, default=38)
    p.add_argument("--check", type=int, default=5)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--readout", action="store_true", help="Train the common action readout and refresh-cost weights"
    )
    mode.add_argument("--order", action="store_true", help="Fit the informant ordering features")
    mode.add_argument(
        "--finish", action="store_true", help="Train score-sensitive end-of-campaign features"
    )
    mode.add_argument("--economy", action="store_true")
    mode.add_argument("--short-turns", action="store_true", help="Tune the three-play, six-slot deck")
    p.add_argument("--seed", type=int, default=101000000)
    p.add_argument("--dev-seed", type=int, default=102000000)
    p.add_argument("--dev-runs", type=int, default=360)
    args = p.parse_args()
    if min(args.check, args.steps, args.runs, args.dev_runs, args.pairs) < 1:
        p.error("All sample counts must be positive")
    train(args)
