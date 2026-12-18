"""Paired one-round evaluation, stratified by level and starting position."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import json
from hashlib import sha256
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.policy import MODEL, Policy, greedy
from plans.silver_city.src.services.red_vine.scenarios import resume

policy = lru_cache(maxsize=1)(Policy)


def game(spec):
    name, seed, model = spec
    campaign = resume(int(name[1:])) if name.startswith('r') else Campaign(int(name), seed)
    env = RoundEnv.from_campaign(campaign)
    scores = []
    for agent in (policy(model), None):
        s = env.reset(seed)
        for step in range(64):
            action = agent(s) if agent else greedy(s)
            s, _, done, info = env.step(action)
            if done:
                scores.extend((int(info['won']), s.score, campaign.hands - s.hands, campaign.discards - s.discards))
                break
        else:
            raise RuntimeError("Transition budget exceeded")
    return scores


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--seed', type=int, default=90000)
    p.add_argument('--runs', type=int, default=100)
    p.add_argument('--workers', type=int, default=5)
    p.add_argument('--model', type=Path, default=MODEL)
    p.add_argument('--output', type=Path, default=Path("logs/redvine/rounds.json"))
    p.add_argument('--cases', nargs='+', default=[str(i) for i in ROOMS] + ['r16','r17','r18','r19','r20'])
    args = p.parse_args()
    if args.runs < 1 or args.workers < 1:
        p.error("Positive --runs and --workers required")
    result = {'source': 'offline', 'runs': args.runs, 'seed': args.seed, 'cases': {},
              'model_sha256': sha256(args.model.read_bytes()).hexdigest()}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for name in args.cases:
            specs = [(name, args.seed + i, args.model) for i in range(args.runs)]
            rows = list(pool.map(game, specs, chunksize=max(1, min(12, args.runs // args.workers))))
            summary = {}
            for start, label in ((0, 'policy'), (4, 'greedy')):
                metrics = [sum(r[j] for r in rows) / len(rows) for j in range(start, start + 4)]
                summary[label] = dict(zip(('win_rate', 'score', 'plays', 'discards'), metrics))
            summary['loss_seeds'] = [args.seed+i for i, row in enumerate(rows) if not row[0]]
            if sha256(args.model.read_bytes()).hexdigest() != result['model_sha256']:
                raise RuntimeError("Model changed during evaluation")
            result['cases'][name] = summary
            print(name, summary['policy'], summary['greedy'], flush=True)
            args.output.parent.mkdir(exist_ok=True, parents=True)
            args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == "__main__":
    main()
