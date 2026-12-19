"""Fit the policy's rollout features to independent full-campaign outcomes.

Sampling and training never access a running game. The evaluation deals are
separate from the policy's short simulations. A single checkpoint supplies
the trunk, attention, actor and both projections.
"""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from time import monotonic
import json
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint, market
from tools.red_vine_native import arena
from tools.evaluate_red_vine_campaign import simulate
from tools.refine_red_vine_joint import jobs_for


class Recorder(joint.JointPolicy):
    """Record public pre-action states from the Python referee."""

    def __init__(self, base):
        super().__init__(base)
        self.search = None
        self.views = []

    def _choose(self, campaign, phase, state=None):
        if phase == 0:
            self.views.append((phase, market._view(campaign, None)))
        return super()._choose(campaign, phase, state)

    def hands(self, state, campaign=None):
        if campaign is not None and not campaign.consumables:
            self.views.append((3, market._view(campaign, state)))
        return super().hands(state, campaign)


def collect(model, args):
    rng = np.random.default_rng(args.seed)
    start = monotonic()
    levels = sorted(joint.ROOMS) + [201, 202, 202, 203, 203, 203, 203, 203, 203, 303, 403, 503]
    saved = []
    cfg = arena.search_config(args.search)
    for i in range(args.episodes):
        level = int(rng.choice(levels))
        model.views = []
        r = simulate(level, args.seed + i, model, model)
        if r["status"] not in ("won", "lost"):
            raise RuntimeError(r)
        rng.shuffle(model.views)
        counts = {0: 0, 3: 0}
        for phase, view in model.views:
            if counts[phase] >= args.quota:
                continue
            rows = arena.decide(model.packed, view, phase, gain=model.gain)
            risk = 1 / (1 + np.exp(-rows[0, 8]))
            if len(rows) > 1 and risk >= cfg[3 if phase == 3 else 4]:
                saved.append((i, phase, view))
                counts[phase] += 1
        if (i + 1) % 25 == 0:
            print("campaigns", i + 1, len(saved), "states", round(monotonic() - start, 1), flush=True)
    if not saved:
        raise ValueError("No eligible states")
    rng.shuffle(saved)
    flat = np.concatenate([v for _, _, v in saved])
    index = np.array([[ep, phase, len(v)] for ep, phase, v in saved], np.int32)
    np.savez_compressed(args.out / "views.npz", index=index, views=flat)
    return saved


def read_views(path):
    with np.load(path, allow_pickle=False) as data:
        index = data["index"]
        views = np.split(data["views"], np.cumsum(index[:, 2])[:-1])
    return [(int(i), int(phase), v) for (i, phase, _), v in zip(index, views, strict=True)]


def label(model, states, args):
    config = arena.search_config(args.search)
    width = int(config[2])

    def replay(pair):
        i, (episode, phase, view) = pair
        if args.draw_head:
            if phase != 3:
                return []
            features = arena.draw_features(view, int(config[0]))
            if not len(features):
                return []
            rows = arena.decide(model.packed, view, phase, gain=model.gain)
            # Gumbel exploration covers alternatives outside the attention
            # window. Evaluation and the live policy never sample this noise.
            rng = np.random.default_rng(args.seed + i)
            scores = rows[:, 4] + rng.gumbel(size=len(rows)) * args.temperature
            chosen = int(np.argmax(rows[:, 4]))
            scores[chosen] = -np.inf
            indices = np.r_[chosen, np.argsort(-scores)[: min(width - 1, len(rows) - 1)]]
            projection = np.zeros((len(rows), 11), np.float32)
            mask = rows[:, 0] == 9
            projection[mask, :10] = features[rows[mask, 3].astype(int)]
            projection[:, 10] = (rows[:, 4] - rows[chosen, 4]) / 13.0
        else:
            projection = np.empty((arena.MAX_ACTIONS, 8), np.float32)
            rows = arena.decide(
                model.packed, view, phase, gain=model.gain, search=config, projection=projection
            )
            indices = np.argsort(-rows[: arena.MAX_ACTIONS, 4], kind="stable")[:width]
        if len(indices) < 2 or not projection.any():
            return []
        jobs = jobs_for([int(view[0])], args.draws, args.label_seed + i * args.draws)
        result = []
        for k in indices:
            # Replay a possible first move in independent copies. Every
            # subsequent move comes from the same network, until the end.
            stats, points, _ = arena.run(
                model.packed, jobs, 1, gain=model.gain, root=view, phase=phase, choice=int(k)
            )
            result.append(
                [
                    i,
                    episode,
                    phase,
                    int(view[0]),
                    int(view[1]),
                    int(k),
                    *projection[k],
                    stats[:, 1].mean(),
                    np.log1p(points[:, 0]).mean(),
                ]
            )
        return result

    rows = []
    start = monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for i, batch in enumerate(pool.map(replay, enumerate(states)), 1):
            rows.extend(batch)
            if i % 100 == 0 or i == len(states):
                print("labels", i, len(states), len(rows), round(monotonic() - start, 1), flush=True)
                np.save(args.out / "labels.npy", np.asarray(rows))
    return np.asarray(rows)


def estimate(dataset, score_weight, ridge):
    # Center within each choice set, so a lucky initial lineup does not
    # create a spurious improvement for all its options at once.
    samples = []
    for group in np.split(dataset, np.flatnonzero(np.diff(dataset[:, 0])) + 1):
        x = group[:, 6:-2]
        y = group[:, -2] + score_weight * group[:, -1]
        samples.append((x - x.mean(0), y - y.mean()))
    x, y = [np.concatenate(q) for q in zip(*samples)]
    scale = np.maximum(x.std(0), 1e-6)
    z = x / scale
    w = np.linalg.solve(z.T @ z + ridge * len(x) * np.eye(x.shape[1]), z.T @ y) / scale
    # Put the learned return on the original logit scale. The last column
    # already contains the logit gap from the actor, so add only its residual.
    w *= max(x[:, -1].std(), 1e-6) / max((x @ w).std(), 1e-6)
    w[-1] -= 1
    return w


def calibrated_projection(data, args):
    """Learn how much the new inputs add to the existing policy.

    Select the scale using out-of-fold whole-campaign returns. Every state
    from the same episode is kept together. Fold zero stays out of fitting.
    """

    def train(rows):
        w = estimate(rows, args.score_weight, args.ridge)
        if args.draw_head:
            w[-1] = 0
        return w

    coeff = train(data)
    if not args.calibrate:
        return coeff
    scales = np.linspace(0.0, 1.0, 21)
    gains = []
    for fold in range(1, 5):
        selected = data[:, 1] % 5 == fold
        if not np.any(selected) or selected.all():
            raise ValueError("Calibration needs four source-episode folds")
        w = train(data[~selected])
        sample = data[selected]
        for g in np.split(sample, np.flatnonzero(np.diff(sample[:, 0])) + 1):
            logits = g[:, -3, None] + np.outer(g[:, 6:-2] @ w, scales)
            y = g[:, -2] + args.score_weight * g[:, -1]
            gains.append(y[logits.argmax(0)] - y[0])
    gains = np.asarray(gains)
    i = gains.mean(0).argmax()
    print(
        "calibration",
        len(gains),
        "states, scale",
        round(scales[i], 2),
        "utility gain",
        gains.mean(0)[i],
        flush=True,
    )
    return coeff * scales[i]


def fit(data, args):
    base = dict(np.load(args.base, allow_pickle=False))
    base["search"] = arena.search_config(args.search)
    weights = base["strategy"]
    heads = [(3, 590)] if args.draw_head else [(0, 4088), (3, 4080)]
    if data.ndim != 2 or data.shape[1] != (19 if args.draw_head else 16) or not np.isfinite(data).all():
        raise ValueError("Mismatched or empty outcome data")
    for phase, pos in heads:
        records = data[data[:, 2] == phase]
        train = records[records[:, 1] % 5 != 0]
        validation = records[records[:, 1] % 5 == 0]
        if not len(train) or not len(validation):
            raise ValueError("Need train and validation states for both phases")
        coef = calibrated_projection(train, args)
        if args.draw_head:
            # Preserve the existing first-stage trunk and learn its additional
            # inputs, in the same units as the original action values.
            coef[-1] = 0
            weights[pos : pos + 10] = coef[:10]
        else:
            weights[pos : pos + 8] = coef
        values = []
        for g in np.split(validation, np.flatnonzero(np.diff(validation[:, 0])) + 1):
            chosen = int(np.argmax(g[:, -3] + g[:, 6:-2] @ coef))
            values.append((chosen != 0, *(g[chosen, -2:] - g[0, -2:])))
        print(
            "phase",
            phase,
            "validation states",
            len(values),
            "change/win/log score",
            np.mean(values, 0),
            "weights",
            coef,
            flush=True,
        )
    np.savez_compressed(args.out / "candidate.npz", **base)
    joint.JointPolicy(args.out / "candidate.npz")


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--episodes", type=int, default=400)
    p.add_argument("--quota", type=int, default=8)
    p.add_argument("--draws", type=int, default=12)
    p.add_argument("--workers", type=int, default=10)
    p.add_argument("--seed", type=int, default=147000000)
    p.add_argument("--label-seed", type=int, default=148000000)
    p.add_argument("--score-weight", type=float, default=0.009)
    p.add_argument("--ridge", type=float, default=0.004)
    p.add_argument(
        "--calibrate", action="store_true", help="Fit residual scale with training-fold returns"
    )
    p.add_argument(
        "--draw-head", action="store_true", help="Fit expected redraw features before attention"
    )
    p.add_argument("--temperature", type=float, default=3.0)
    p.add_argument("--search", nargs=6, type=float, default=[32, 18, 7, 0.14, 0.17, 3])
    inputs = p.add_mutually_exclusive_group()
    inputs.add_argument("--views", type=Path)
    inputs.add_argument("--labels", type=Path)
    args = p.parse_args()
    if min(args.episodes, args.quota, args.draws, args.workers, args.ridge) <= 0:
        p.error("Invalid sample counts or regularization")
    args.out.mkdir(exist_ok=True, parents=True)
    model = Recorder(args.base)
    with np.load(args.base, allow_pickle=False) as checkpoint:
        populated = (
            model.packed is None
            or np.any(checkpoint["strategy"][4080:])
            or (args.draw_head and np.any(checkpoint["strategy"][590:600]))
        )
    if populated:
        p.error("Start from a checkpoint without a fitted rollout head")
    with (args.out / "config.json").open("x", encoding="utf8") as stream:
        json.dump(
            dict(vars(args), sha256=sha256(args.base.read_bytes()).hexdigest()),
            stream,
            default=str,
            indent=2,
        )
    if args.labels:
        data = np.load(args.labels, allow_pickle=False)
    else:
        views = read_views(args.views) if args.views else collect(model, args)
        data = label(model, views, args)
    fit(data, args)


if __name__ == "__main__":
    main()
