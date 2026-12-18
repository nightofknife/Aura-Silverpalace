"""Offline, reward-only fine-tuning of the existing PC route network.

The simulator receives the unmodified RouteFollower and RouteActor. There are
no target actions. Mirrored parameter search compares complete episodes with
the same starting pose, route, camera delay and timing noise in each pair.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.pc_motion.look import CommandEnv, MODEL_VERSION
from plans.silver_city.src.services.drive_look import PROFILE
from plans.silver_city.src.services.route_actor import RouteActor, WEIGHTS
from plans.silver_city.src.services.route_follower import RouteFollower
from tools.collect_silver_route import scenarios
from tools.evaluate_silver_route import ShiftDelay
from tools.rollout_silver_forward import play


@dataclass(frozen=True)
class Outcome:
    completed: bool
    elapsed_s: float
    mean_cm: float
    peak_cm: float
    end_cm: float
    corridor_cm: float
    radius_cm: float


@dataclass(frozen=True)
class TimeReward:
    """The only positive signal is completing the whole route in less simulated time."""

    time_scale_s: float = 20.0

    def __post_init__(self):
        if not math.isfinite(self.time_scale_s) or self.time_scale_s <= 0:
            raise ValueError("Time scale must be finite and positive")

    def __call__(self, result: Outcome) -> float:
        if not result.completed:
            return 0.0
        if not math.isfinite(result.elapsed_s) or result.elapsed_s < 0:
            raise ValueError("Invalid elapsed time")
        return self.time_scale_s / (self.time_scale_s + result.elapsed_s)


# Library callers and the command line use the same default.
Reward = TimeReward


@dataclass(frozen=True)
class LegacyReward:
    """Old distance-weighted objective, retained only to reproduce earlier training."""

    mean_cost_s: float = 2.0
    peak_cost_s: float = 8.0
    end_cost_s: float = 0.5
    time_scale_s: float = 20.0

    def __post_init__(self):
        costs = self.mean_cost_s, self.peak_cost_s, self.end_cost_s
        if any(not math.isfinite(v) or v < 0 for v in costs):
            raise ValueError("Reward costs must be finite and nonnegative")
        if not math.isfinite(self.time_scale_s) or self.time_scale_s <= 0:
            raise ValueError("Time scale must be finite and positive")

    def __call__(self, result: Outcome) -> float:
        if not result.completed:
            return 0.0
        if not all(math.isfinite(x) and x >= 0 for x in (
            result.elapsed_s, result.mean_cm, result.peak_cm, result.end_cm,
        )) or not all(math.isfinite(x) and x > 0 for x in (result.corridor_cm, result.radius_cm)):
            raise ValueError("Invalid episode measurements")
        cost = (
            result.elapsed_s
            + self.mean_cost_s * result.mean_cm / result.corridor_cm
            + self.peak_cost_s * (result.peak_cm / result.corridor_cm) ** 4
            + self.end_cost_s * (result.end_cm / result.radius_cm) ** 2
        )
        return self.time_scale_s / (self.time_scale_s + cost)


def run_episode(env, actor, case):
    controller = None

    def make_follower(*args, **kwargs):
        nonlocal controller
        controller = RouteFollower(*args, **kwargs)
        return controller

    result, _ = play(env, actor, case, follower=make_follower)
    line = controller.line
    return Outcome(
        completed=result["settled"] and result["hit"] and result["passed"] == 1,
        elapsed_s=result["elapsed_ms"] / 1000,
        mean_cm=line.error_sum / max(line.mean_weight, 1.0),
        peak_cm=controller.max_deviation,
        end_cm=result["error"],
        corridor_cm=controller.path.corridor_cm,
        radius_cm=controller.path.radius_cm,
    )


def scenario_batch(seed, count):
    """Synthetic geometry only. Neither field logs nor demonstration labels are consumed."""
    rng = random.Random(seed)
    batch = []
    for case in scenarios(seed, count, long_arcs=bool(seed % 2)):
        batch.append(dict(case, sticky=rng.choice((0.0, 0.1, 1.1)), jitter=rng.choice((0.0, 0.025, 0.05))))
    return batch


def missed_training_cases(batch, results):
    """Keep only geometry and timing, never model actions or validation cases."""
    n = len(batch)
    if not n or len(results) % n:
        raise ValueError("Incomplete paired training results")
    return [case for i, case in enumerate(batch) if any(not r.completed for r in results[i::n])]


def prepare_replay(pool, center, seed, count, reward):
    """Seed the training buffer from a disjoint set of simulated trials."""
    if count == 0:
        return [], None
    # Positive seeds immediately below the run seed. The fixed validation
    # cases use +1,+2; fresh training batches start at +101.
    cases = scenario_batch(seed - 2, count // 2) + scenario_batch(seed - 1, count - count // 2)
    _, output = compare(pool, [center], cases, reward)
    return missed_training_cases(cases, output)[-128:], stats(output, reward)


def replay_sample(replay, count, rng):
    """Keep a mixture of the original timings and fresh frame noise."""
    selected = rng.sample(replay, min(len(replay), count))
    return [
        dict(item, seed=rng.randrange(10_000_000)) if n % 2 else item
        for n, item in enumerate(selected)
    ]


def read_head(actor):
    return np.column_stack((actor.params["out.weight"], actor.params["out.bias"]))


def set_head(actor, head):
    if head.shape != (6, 65) or not np.isfinite(head).all():
        raise ValueError("Invalid policy readout")
    actor.params["out.weight"] = np.ascontiguousarray(head[:, :-1], dtype=np.float32)
    actor.params["out.bias"] = np.ascontiguousarray(head[:, -1], dtype=np.float32)


def export_checkpoint(source, dest, head):
    with np.load(source, allow_pickle=False) as f:
        data = {key: f[key] for key in f.files}
    data["out.weight"] = head[:, :-1].astype(np.float32)
    data["out.bias"] = head[:, -1].astype(np.float32)
    with dest.open("xb") as fd:
        np.savez(fd, **data)
    assert np.array_equal(read_head(RouteActor(dest)), head)
    return sha256(dest.read_bytes()).hexdigest()


def initialize(weights):
    global actor, envs
    actor = RouteActor(weights)
    envs = {}


def measure(task):
    head, case = task
    set_head(actor, head)
    key = case["response"], case["sticky"]
    if key not in envs:
        simulator = ShiftDelay if key[1] else CommandEnv
        envs[key] = simulator(response=key[0])
        envs[key].hold_s = key[1]
    return run_episode(envs[key], actor, case)


def compare(pool, heads, cases, reward):
    results = list(pool.map(measure, ((h, c) for h in heads for c in cases), chunksize=2))
    scores = np.array([reward(r) for r in results]).reshape(len(heads), len(cases))
    return scores.mean(axis=1), results


def update(center, noise, scores, step_size):
    """A tied pair contributes no direction. Identical reward leaves every weight untouched."""
    n = len(noise)
    diff = scores[:n] - scores[n:]
    if not np.any(diff):
        return center.copy()
    # Bound the influence of a single failed rollout on this batch.
    scale = np.median(np.abs(diff[diff != 0]))
    direction = np.clip(diff / scale, -2.0, 2.0)
    direction /= np.linalg.norm(direction)
    step = np.tensordot(direction, noise, axes=1)
    return (center + step_size * step).astype(np.float32)


def stats(results, reward):
    return dict(
        episodes=len(results),
        completed=sum(r.completed for r in results),
        score=float(np.mean([reward(r) for r in results])),
        seconds=round(sum(r.elapsed_s for r in results), 3),
        p95_peak_cm=round(float(np.percentile([r.peak_cm for r in results], 95)), 3),
        max_peak_cm=round(max(r.peak_cm for r in results), 3),
        mean_cm=round(float(np.mean([r.mean_cm for r in results])), 3),
        max_end_cm=round(max(r.end_cm for r in results), 3),
    )


def train(args):
    model = RouteActor(args.weights)
    if model.look_profile != PROFILE:
        raise ValueError("Start from a current PC camera profile")
    rng = np.random.default_rng(args.seed)
    center = read_head(model)
    # Same zero-mean perturbation for every logit. The two bounded camera
    # outputs have smaller units. No action is selected by the optimizer.
    scale = np.full_like(center, 0.085)
    scale[:, -1] = 1.0
    scale[4:, :-1] = 0.0008
    scale[4:, -1] = 0.004
    reward = (
        TimeReward(args.time_scale_s) if args.objective == "time" else
        LegacyReward(args.mean_cost_s, args.peak_cost_s, args.end_cost_s, args.time_scale_s)
    )
    replay_rng = random.Random(args.seed)
    validation = scenario_batch(args.seed + 1, args.validation // 2)
    validation += scenario_batch(args.seed + 2, args.validation - len(validation))
    args.directory.mkdir(parents=True, exist_ok=False)
    info = dict(
        objective=args.objective, simulator=MODEL_VERSION, initial_sha256=sha256(args.weights.read_bytes()).hexdigest(),
        profile=model.look_profile, horizon_m=model.horizon_m, reward=asdict(reward),
        seed=args.seed, pairs=args.pairs, batch=args.batch, rounds=args.rounds,
        validation=args.validation, every=args.every, step_size=args.step_size, replay=args.replay,
        mine=args.mine, exploration=args.exploration,
    )
    (args.directory / "settings.json").write_text(json.dumps(info, indent=2), encoding="utf8")
    start = time.perf_counter()
    best_score, best_step = -1.0, -1
    with ProcessPoolExecutor(max_workers=args.jobs, initializer=initialize, initargs=(args.weights,)) as pool:
        replay, discovery = prepare_replay(pool, center, args.seed, args.mine, reward)
        if discovery is not None:
            (args.directory / "discovery.json").write_text(json.dumps(
                dict(summary=discovery, cases=replay), indent=2, allow_nan=False,
            ), encoding="utf8")
            print("training replay", discovery, flush=True)
        with (args.directory / "training.jsonl").open("x", encoding="utf8") as log:
            for step in range(args.rounds + 1):
                row = dict(step=step)
                if step:
                    batch_seed = args.seed + 100 + step
                    batch = scenario_batch(batch_seed, args.batch)
                    if args.mine:
                        batch.extend(replay_sample(replay, args.replay, replay_rng))
                    elif args.replay:
                        batch.extend(replay_rng.sample(replay, min(len(replay), args.replay)))
                    noise = rng.standard_normal((args.pairs, *center.shape), dtype=np.float32)
                    noise *= scale * (args.exploration * (1.0 - 0.6 * (step - 1) / args.rounds))
                    heads = np.concatenate((center + noise, center - noise))
                    scores, results = compare(pool, heads, batch, reward)
                    center = update(center, noise, scores, args.step_size)
                    row.update(train_seed=batch_seed, train=stats(results, reward))
                    if args.replay:
                        # Do not fill the buffer with slight variants of its own entries.
                        missed = missed_training_cases(batch, results)
                        if args.mine:
                            missed = [case for case in missed if case in batch[:args.batch]]
                        replay.extend(case for case in missed if case not in replay)
                        replay = replay[-128:]
                        row.update(replayed=len(batch) - args.batch, replay_size=len(replay))
                if step % args.every == 0 or step == args.rounds:
                    _, output = compare(pool, [center], validation, reward)
                    row["validation"] = stats(output, reward)
                    row["sha256"] = export_checkpoint(args.weights, args.directory / f"step-{step:03}.npz", center)
                    if row["validation"]["score"] > best_score:
                        best_score, best_step = row["validation"]["score"], step
                        best = center.copy()
                    row["best_step"] = best_step
                row["wall_s"] = round(time.perf_counter() - start, 2)
                print(json.dumps(row), file=log, flush=True)
                print(json.dumps(row), flush=True)
    digest = export_checkpoint(args.weights, args.directory / "candidate.npz", best)
    summary = dict(best_step=best_step, score=best_score, sha256=digest, final_step=args.rounds,
                   final_sha256=row["sha256"], **info)
    (args.directory / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--weights", type=Path, default=WEIGHTS)
    parser.add_argument("--seed", type=int, default=6172900)
    parser.add_argument("--rounds", type=int, default=32)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--replay", type=int, default=0,
                        help="Extra past unsuccessful training cases per batch, without target actions")
    parser.add_argument("--mine", type=int, default=0,
                        help="Initial synthetic cases for discovering rare failed episodes")
    parser.add_argument("--exploration", type=float, default=1.0,
                        help="Common parameter noise multiplier for all output channels")
    parser.add_argument("--validation", type=int, default=48)
    parser.add_argument("--every", type=int, default=4)
    parser.add_argument("--step-size", type=float, default=0.6)
    parser.add_argument("--jobs", type=int, default=6)
    defaults = LegacyReward()
    parser.add_argument("--mean-cost-s", type=float, default=defaults.mean_cost_s)
    parser.add_argument("--peak-cost-s", type=float, default=defaults.peak_cost_s)
    parser.add_argument("--end-cost-s", type=float, default=defaults.end_cost_s)
    parser.add_argument("--time-scale-s", type=float, default=defaults.time_scale_s)
    parser.add_argument("--objective", choices=("time", "legacy"), default="time",
                        help="Use elapsed time only, or explicitly reproduce the historical distance costs")
    args = parser.parse_args()
    if min(args.rounds, args.pairs, args.batch, args.every, args.jobs) < 1 or args.validation < 2:
        parser.error("Use positive sample counts and at least two validation routes")
    if args.seed < 0 or not 0 < args.step_size <= 2 or not 0 <= args.replay <= 128:
        parser.error("Expected a nonnegative seed, a step size in (0, 2] and 0–128 replay cases")
    if args.mine and (args.mine < 2 or args.seed < 2 or not args.replay):
        parser.error("Initial discovery requires at least two cases, a seed >= 2 and --replay")
    if not 0 < args.exploration <= 2:
        parser.error("Exploration must be in (0, 2]")
    os.environ["OPENBLAS_NUM_THREADS"] = os.environ["OMP_NUM_THREADS"] = "1"
    if args.objective == "time" and (args.mean_cost_s, args.peak_cost_s, args.end_cost_s) != (
        defaults.mean_cost_s, defaults.peak_cost_s, defaults.end_cost_s,
    ):
        parser.error("Distance costs require --objective legacy")
    train(args)


if __name__ == "__main__":
    main()
