"""First stage: fit the inventory-action residual with full campaign returns."""

import argparse
import ctypes as ct
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint
from tools.red_vine_native.runtime import runtime, STATS

FEATURES = 4096
SIZE = FEATURES + 256


def role_rates(rate):
    """Only train the joint interaction rows, preserving the shared action prior."""
    result = np.zeros(SIZE)
    result[600:1200] = rate  # SKU by role, 100 consecutive IDs per role.
    for family in range(7):
        i = 32 + 20 * family + 9
        result[i : i + 6] = rate
    result[2200:2254] = rate  # phase/action family by role
    result[3981:4053] = rate  # role-2 informant by immediate deficit
    return result


def batch(net, weights, jobs, workers, train=0, temperature=1.0):
    jobs = np.ascontiguousarray(jobs, np.int32)
    w = np.ascontiguousarray(weights, np.float32)
    if (
        not len(jobs)
        or jobs.shape != (len(jobs), 2)
        or not set(jobs[:, 0]) <= joint.ROOMS.keys()
        or net.shape != (joint.SIZE,)
        or net.dtype != np.float32
        or not net.flags.c_contiguous
        or w.shape != (SIZE,)
        or not np.isfinite(w).all()
        or not 1 <= workers <= 64
    ):
        raise ValueError("Invalid strategy batch")
    fn = runtime().strategy_batch
    p, i = ct.c_void_p, ct.c_int
    fn.argtypes = [p, i, p, i, p, i, i, i, ct.c_float, p, p, p, p]
    grad = np.zeros(SIZE, np.float64)
    stats = np.zeros((len(jobs), STATS), np.int32)
    points = np.zeros((len(jobs), 3), np.float64)
    error = ct.create_string_buffer(512)
    if fn(
        net.ctypes.data,
        net.size,
        w.ctypes.data,
        w.size,
        jobs.ctypes.data,
        len(jobs),
        workers,
        train,
        temperature,
        grad.ctypes.data,
        stats.ctypes.data,
        points.ctypes.data,
        error,
    ):
        raise RuntimeError(error.value.decode(errors="replace"))
    return stats, grad, points


def train(args):
    net = joint.JointPolicy(args.base).net
    digest = sha256(args.base.read_bytes()).hexdigest()
    rng = np.random.default_rng(args.seed)
    levels = list(sorted(joint.ROOMS))
    train_levels = levels + [108, 201, 202, 203, 203, 203, 403, 503, 603]
    jobs = np.array([(level, args.dev_seed + i) for i, level in enumerate(levels * args.runs)], np.int32)
    params = np.zeros(SIZE)
    if args.resume:
        with np.load(args.resume, allow_pickle=False) as f:
            if f["base"].item() != digest:
                raise ValueError("Incompatible base")
            params[:] = f["params"]
    else:
        # Warm start a positive marginal value for the cash seal, conditional
        # on a healthy balance. All coefficients are trainable.
        params[285] = 5.0
        params[2464] = 6.0
        params[1504] = 2.0
        params[2300] = -3.0
        params[2301] = 1.0
        params[152] = -1.0
        params[32] = -0.35
        params[37] = 0.5
    m, v = np.zeros_like(params), np.zeros_like(params)
    rate = role_rates(args.lr) if args.role_interactions else np.full(SIZE, args.lr)
    rate[FEATURES:] = 0.024
    start = monotonic()
    args.out.mkdir(parents=True, exist_ok=True)
    failures = []
    with (args.out / "history.jsonl").open("x", encoding="utf8") as history:
        (args.out / "config.json").write_text(
            json.dumps(vars(args), default=str, indent=2), encoding="utf8"
        )
        for step in range(args.steps + 1):
            temp = args.temp + (args.end_temp - args.temp) * step / args.steps
            if step:
                seeds = np.arange(args.batch) + args.seed + (step - 1) * args.batch
                sample = np.column_stack((rng.choice(train_levels, size=args.batch), seeds))
                k = min(int(args.batch * args.replay), len(failures))
                if k:
                    sample[:k] = np.array(failures)[rng.choice(len(failures), k, replace=False)]
                mode = 1 if step <= args.shaping else step + 10
                stats, g, _ = batch(net, params, sample, args.workers, mode, temp)
                failures.extend(sample[k:][stats[k:, 1] == 0].tolist())
                failures = failures[-8192:]
                g /= len(sample)
                m = 0.9 * m + 0.1 * g
                v = 0.99 * v + 0.01 * g * g
                params += (
                    rate
                    * (1 - 0.8 * step / args.steps)
                    * (m / (1 - 0.9**step))
                    / (np.sqrt(v / (1 - 0.99**step)) + 0.0002)
                )
            if step % args.check == 0 or step == args.steps:
                test, _, points = batch(net, params, jobs, args.workers)
                record = dict(
                    step=step,
                    time=round(monotonic() - start, 1),
                    wins=int(test[:, 1].sum()),
                    total=len(test),
                    mean=int(points[:, 0].mean()),
                    median=int(np.median(points[:, 0])),
                    levels=test[:, 1].reshape(args.runs, -1).sum(0).tolist(),
                    actions=test[:, 4:12].mean(axis=0).round(2).tolist(),
                )
                print(
                    step,
                    record["time"],
                    record["wins"],
                    record["total"],
                    record["median"],
                    record["actions"],
                    flush=True,
                )
                np.savez_compressed(
                    args.out / f"step{step}.npz", base=digest, params=params.astype(np.float32)
                )
                print(json.dumps(record), file=history, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--seed", type=int, default=52000000)
    parser.add_argument("--dev-seed", type=int, default=57000000)
    parser.add_argument("--runs", type=int, default=60)
    parser.add_argument("--steps", type=int, default=1400)
    parser.add_argument("--shaping", type=int, default=0)
    parser.add_argument("--check", type=int, default=100)
    parser.add_argument("--batch", type=int, default=192)
    parser.add_argument("--replay", type=float, default=0.12)
    parser.add_argument("--temp", type=float, default=0.85)
    parser.add_argument("--end-temp", type=float, default=0.35)
    parser.add_argument("--lr", type=float, default=0.038)
    parser.add_argument(
        "--role-interactions",
        action="store_true",
        help="Freeze all policy rows that are independent of the opponent",
    )
    args = parser.parse_args()
    if (
        not 0 <= args.replay < 1
        or min(
            args.runs, args.workers, args.steps, args.batch, args.check, args.temp, args.end_temp, args.lr
        )
        <= 0
    ):
        parser.error("Invalid training schedule")
    train(args)
