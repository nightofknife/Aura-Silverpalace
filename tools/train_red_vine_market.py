"""Learn shop, ordering and consumable actions by on-policy Monte Carlo policy gradient."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.policy import MODEL
from tools.red_vine_native.runtime import ACTOR, SIZE, VERSION, play_net, rollout


def train(args):
    net = play_net()
    rng = np.random.default_rng(args.seed)
    w = np.zeros(SIZE)
    if args.resume:
        with np.load(args.resume, allow_pickle=False) as ckpt:
            if (ckpt['version'] != VERSION or str(ckpt['algorithm']) != 'reinforce'
                    or str(ckpt['play_sha256']) != sha256(MODEL.read_bytes()).hexdigest()):
                raise ValueError("Incompatible REINFORCE checkpoint")
            source = ckpt['weights']
            if source.shape == (6, SIZE):
                heads = source[np.array(args.roles or range(1, 7)) - 1]
                if not np.all(heads == heads[0]):
                    raise ValueError("Select a single role or roles sharing the same initial weights")
                source = heads[0]
            if source.shape != (SIZE,) or not np.isfinite(source).all():
                raise ValueError("Invalid weights")
            w[:] = source
    m = np.zeros_like(w)
    v = np.zeros_like(w)
    levels = np.array([k for k in ROOMS if not args.roles or k//100 in args.roles])
    lr = np.full(SIZE, args.lr)
    lr[ACTOR:] = .035
    t = time.monotonic()
    args.out.mkdir(exist_ok=True, parents=True)
    failures = []
    with (args.out/"history.jsonl").open('x', encoding='utf-8') as f:
        (args.out/"args.json").write_text(json.dumps(vars(args),default=str,indent=2))
        for step in range(1, args.updates+1):
            start = args.seed + (step-1)*args.batch
            seeds = np.arange(start, start+args.batch)
            jobs = np.column_stack((rng.choice(levels, size=args.batch), seeds))
            replay = min(len(failures), int(args.batch*args.replay))
            if replay:
                jobs[:replay] = np.asarray(failures)[rng.choice(len(failures),replay,replace=False)]
            stats, g = rollout(net, w, jobs, args.workers, step+1 if args.terminal else 1)
            if args.replay:
                # Replay initial conditions only. All decisions are freshly
                # sampled from the current actor with independent randomness.
                failures.extend(jobs[replay:][stats[replay:,1]==0].tolist())
                failures = failures[-2048:]
            g /= len(jobs)
            m = .9*m + .1*g
            v = .99*v + .01*g*g
            rate = lr * max(.25, 1 - .8*step/args.updates)
            w += rate*(m/(1-.9**step))/(np.sqrt(v/(1-.99**step))+.0001)
            record = dict(update=step, seconds=round(time.monotonic()-t,2), seed=start,
                          won=int(stats[:,1].sum()), cleared=int(stats[:,0].sum()),
                          stats=stats.sum(0).tolist())
            if step==1 or step%args.check==0 or step==args.updates:
                test_seeds = np.arange(args.validation_seed,args.validation_seed+len(levels)*args.runs)
                test = np.column_stack((np.tile(levels,args.runs), test_seeds))
                check,_ = rollout(net, w, test, args.workers, False)
                record.update(dev_won=int(check[:,1].sum()), dev_n=len(check),
                              dev_cleared=int(check[:,0].sum()), dev_stats=check.sum(0).tolist())
                np.savez_compressed(args.out/f"step{step}.npz", weights=w.astype(np.float32),
                                    algorithm="reinforce", version=VERSION, step=step,
                                    play_sha256=sha256(MODEL.read_bytes()).hexdigest(),
                                    seed=args.seed, batch=args.batch)
                print(step, round(time.monotonic()-t,1), 'seconds train',record['won'], 'dev',
                      record['dev_won'], '/', len(check), 'cleared',record['dev_cleared'],
                      'actions',record['dev_stats'][4:12], flush=True)
            f.write(json.dumps(record)+'\n')
            f.flush()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--seed', type=int, default=1000000)
    p.add_argument('--validation-seed', type=int, default=6000000)
    p.add_argument('--batch', type=int, default=128)
    p.add_argument('--updates', type=int, default=600)
    p.add_argument('--lr', type=float, default=.065)
    p.add_argument('--check', type=int, default=30)
    p.add_argument('--runs', type=int, default=5)
    p.add_argument('--workers', type=int, default=6)
    p.add_argument('--roles', type=int, nargs='+', choices=range(1,7))
    p.add_argument('--resume', type=Path)
    p.add_argument('--terminal', action='store_true')
    p.add_argument('--replay', type=float, default=0.)
    args = p.parse_args()
    if not 0 <= args.replay < 1 or (args.replay and not args.terminal):
        p.error("Failure-start sampling requires --terminal and a fraction in [0, 1)")
    if min(args.check, args.runs, args.batch, args.updates, args.lr) <= 0:
        p.error("Positive training counts and rate required")
    train(args)
