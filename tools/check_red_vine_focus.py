"""Compare frozen checkpoints on independent campaigns and a resampled 20114 opening."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.refine_red_vine_joint import observations, jobs_for, joint, simulate
from plans.silver_city.src.services.red_vine.campaign_data import initial_deck
from plans.silver_city.src.services.red_vine.score import Card
from plans.silver_city.src.services.red_vine.env import RoundEnv


def resample(first, seed):
    """Assume 52 base cards plus the eleven stones from the visible 39.
    The actual hidden draw order is not known and is never a model input.
    """
    rng = Random(seed)
    rest = list(initial_deck(2))
    for card in first.hand:
        if card.buff != 8:
            rest.remove(card)
    for _ in range(first.deck_count-len(rest)):
        rest.append(Card(rng.randint(1,13), rng.randint(1,4), 8))
    if len(rest) != first.deck_count:
        raise ValueError("Unexpected deck size")
    env = RoundEnv(deck=first.hand+tuple(rest),target=first.target,hands=first.hands,
                   discards=first.discards,levels=first.levels,jokers=first.jokers,
                   round_id=first.round_id,money=first.money,hand_limit=len(first.hand))
    env.reset(seed)
    env.held = list(range(len(first.hand)))
    env.pile = list(range(len(first.hand),len(env.cards)))
    rng.shuffle(env.pile)
    env._draw()
    if env.state.hand != first.hand:
        raise ValueError("Opening hand changed")
    return env


def partial(args):
    path, seeds = args
    net = joint.JointPolicy(path)
    first = next(observations())
    result = []
    for seed in seeds:
        game = resample(first, seed)
        while not game.done:
            game.step(net(game.state))
        result.append((int(game.state.score>=first.target),game.state.score))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before',type=Path,required=True)
    parser.add_argument('--after',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=10)
    parser.add_argument('--seed',type=int,default=34000000)
    parser.add_argument('--runs',type=int,default=2000)
    parser.add_argument('--draws',type=int,default=1000)
    args = parser.parse_args()
    if not (1 <= args.workers <= 60 and 1 <= args.runs <= 20000 and 1 <= args.draws <= 100000):
        parser.error("Invalid sample counts")
    levels = sorted(joint.ROOMS)
    jobs = jobs_for(levels,args.runs,args.seed)
    draws = range(args.seed+len(jobs),args.seed+len(jobs)+args.draws)
    report = dict(seed=args.seed, runs=args.runs, draws=args.draws)
    results = {}
    for label,path in [('before',args.before),('after',args.after)]:
        stats, points = simulate(jobs,args.workers,path)
        wins = stats[:,1].astype(bool)
        results[label]=wins
        row = dict(sha256=sha256(path.read_bytes()).hexdigest(),wins=int(wins.sum()),
                   total=len(wins),median=float(np.median(points[:,0])),mean=float(points[:,0].mean()),
                   levels={str(k):int(wins[jobs[:,0]==k].sum()) for k in levels},
                   failures=[[int(l),int(s),int(r)] for (l,s),r in zip(jobs[~wins],stats[~wins,12])])
        print(label,row["wins"],row["levels"],row["mean"],row["median"],flush=True)
        report[label]=row
    report["gained"]=int((~results['before'] & results['after']).sum())
    report["lost"]=int((results['before'] & ~results['after']).sum())
    args.output.parent.mkdir(exist_ok=True,parents=True)
    args.output.write_text(json.dumps(report,indent=2),encoding='utf8')
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for label,path in [('before',args.before),('after',args.after)]:
            batches=pool.map(partial,[(path, draws[i::args.workers]) for i in range(args.workers)])
            replay=np.asarray([v for batch in batches for v in batch])
            report[label]["resampled"]=dict(wins=int(replay[:,0].sum()),games=len(replay),
                                             mean=float(replay[:,1].mean()))
            print(label,report[label]["resampled"],flush=True)
    args.output.write_text(json.dumps(report,indent=2),encoding='utf8')


if __name__ == '__main__':
    main()
