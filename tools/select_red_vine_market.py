"""Choose trained role heads using disjoint development campaigns, never demonstrations."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.policy import MODEL
from tools.red_vine_native.runtime import SIZE, VERSION, play_net, rollout


def select(options, seed, runs, workers, out):
    choices = {}
    report = []
    net = play_net()
    digest = sha256(MODEL.read_bytes()).hexdigest()
    for spec in options:
        roles, name = spec.split("=", 1)
        subset = {int(v) for v in roles.split(',')}
        if not subset or not subset <= set(range(1, 7)):
            raise ValueError("Expected a list of roles in 1..6")
        path = Path(name)
        with np.load(path, allow_pickle=False) as data:
            if (int(data["version"]) != VERSION or str(data["algorithm"]) != "reinforce"
                    or str(data["play_sha256"]) != digest or data["weights"].shape != (SIZE,)):
                raise ValueError(f"Not a matching RL checkpoint: {path}")
            weights = data["weights"]
        # Same seed on each (level, repetition) across all contenders.
        jobs = np.array([(k, seed + i * len(ROOMS) + j)
                         for i in range(runs) for j, k in enumerate(ROOMS) if k//100 in subset])
        stats, _ = rollout(net, weights, jobs, workers, False)
        for role in sorted(subset):
            rows = stats[jobs[:, 0]//100 == role]
            metric = (int(rows[:, 1].sum()), int(rows[:, 0].sum()))
            report.append(dict(role=role, checkpoint=name, wins=metric[0], games=len(rows),
                               cleared=metric[1], sha256=sha256(path.read_bytes()).hexdigest()))
            if role not in choices or metric > choices[role][0]:
                choices[role] = (metric, weights, name)
            print(role, name, metric[0], '/', len(rows), flush=True)
    if len(choices) != 6:
        raise ValueError("Provide checkpoints for all six roles")
    heads = [choices[k] for k in range(1,7)]
    out.parent.mkdir(exist_ok=True, parents=True)
    np.savez_compressed(out, weights=np.stack([v[1] for v in heads]), version=VERSION,
                        play_sha256=digest, algorithm="reinforce", sources=[v[2] for v in heads])
    out.with_suffix('.json').write_text(json.dumps(dict(seed=seed, runs=runs, candidates=report,
                                                        selected=[v[2] for v in heads]), indent=2))
    print([v[2] for v in heads])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("options", nargs="+", help="One or more role1,role2=checkpoint.npz")
    p.add_argument("--seed", type=int, default=9000000)
    p.add_argument("--runs", type=int, default=200)
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.runs < 1 or args.out.suffix != ".npz":
        p.error("Positive runs and an NPZ filename are required")
    select(args.options, args.seed, args.runs, args.workers, args.out)
