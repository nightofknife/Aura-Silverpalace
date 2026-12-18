"""On-policy Monte Carlo control. Starts with random weights and simulated rounds only."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from random import Random
import json
import os
import sys
from time import monotonic

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plans.silver_city.src.services.red_vine.policy import (
    GAMMA, NEXT_ROUND, MODEL, VERSION, Policy, candidates, describe,
)
from plans.silver_city.src.services.red_vine.scenarios import training_campaign, training_round
from plans.silver_city.src.services.red_vine.env import RoundEnv


def episode(seed, layers, epsilon):
    rng = Random(2_000_000 + seed)
    campaign = training_campaign(seed)
    env = RoundEnv.from_campaign(campaign)
    s = env.reset(3_000_000 + seed)
    first = True
    path = []
    while True:
        moves = candidates(s)
        x = describe(s, moves, lookahead=first)
        if rng.random() < epsilon:
            pick = rng.randrange(len(moves))
        else:
            q = Policy.predict(x, layers)
            pick = int(rng.choice(np.flatnonzero(q == q.max())))
        s, r, done, info = env.step(moves[pick].action)
        path.append((x[pick].copy(), r, NEXT_ROUND if done else 1.))
        if done and first and info["won"] and campaign.round_index < len(campaign.room.targets):
            campaign.finish_round(s.score, s.hands, discards_left=s.discards, money=s.money,
                                  deck=env.deck, jokers=s.jokers, levels=s.levels, held=s.hand,
                                  played=s.played)
            campaign.next_round()
            env = RoundEnv.from_campaign(campaign)
            s = env.reset(4_000_000 + seed)
            first = False
            continue
        if done:
            break
    # Regress the return *after* the action. Its immediate reward is known
    # to the forward model. Targets never contain an action index or a label.
    samples = []
    future = 0.
    for row, r, discount in reversed(path):
        future *= discount
        if row[1] > 0:
            samples.append((row[2:], future / row[1]))
        future = r + GAMMA * future
    return samples, info["won"], len(path), future


def batch(job):
    seeds, weights, epsilon = job
    return [episode(i, weights, epsilon) for i in seeds]


def export(net):
    return [(layer.weight.detach().numpy().T.copy(), layer.bias.detach().numpy().copy())
            for layer in net if hasattr(layer, 'weight')]


def train(args):
    import torch
    from torch import nn
    torch.manual_seed(args.seed)
    torch.set_num_threads(2)
    s = training_round(args.seed).reset(args.seed + 3_000_000)
    example = describe(s, candidates(s))
    net = nn.Sequential(nn.Linear(example.shape[1]-2, 64), nn.ReLU(), nn.Linear(64, 32),
                        nn.ReLU(), nn.Linear(32, 1), nn.Sigmoid())
    optim = torch.optim.AdamW(net.parameters(), lr=.003)
    start = monotonic()
    history, replay, snapshots = [], [], []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for k in range(args.iterations):
            epsilon = max(.025, .55 * .76**k)
            weights = export(net)
            lo = args.seed + k * args.rounds
            jobs = [(range(i, min(i+16, lo+args.rounds)), weights, epsilon)
                    for i in range(lo, lo+args.rounds, 16)]
            samples, wins, steps, total = [], 0, 0, 0.
            for chunk in pool.map(batch, jobs):
                for pairs, won, size, value in chunk:
                    samples.extend(pairs)
                    wins += won
                    steps += size
                    total += value
            replay.append(samples)
            replay = replay[-3:]
            inputs, returns = zip(*(p for seq in replay for p in seq))
            x = torch.from_numpy(np.stack(inputs))
            y = torch.tensor(returns, dtype=torch.float32)
            for _ in range(6):
                for ids in torch.randperm(len(x)).split(256):
                    loss = nn.functional.mse_loss(net(x[ids]).flatten(), y[ids])
                    optim.zero_grad()
                    loss.backward()
                    optim.step()
            status = dict(iteration=k+1, epsilon=round(epsilon, 5), wins=wins, steps=steps,
                          mean_return=round(total/args.rounds, 5), samples=len(samples))
            history.append(status)
            snapshots.append(export(net))
            snapshots = snapshots[-args.average:]
            print(status, round(monotonic()-start, 1), 'seconds', flush=True)
    # All checkpoints belong to the same fresh run. Parameter averaging
    # reduces variance from the final minibatches without a reference policy.
    for i, layer in enumerate(net[::2]):
        layer.weight.detach().copy_(torch.from_numpy(np.mean([v[i][0] for v in snapshots], axis=0).T))
        layer.bias.detach().copy_(torch.from_numpy(np.mean([v[i][1] for v in snapshots], axis=0)))
    output = {'version': VERSION, 'seed': args.seed, 'rounds': args.rounds,
              'iterations': args.iterations, 'average': len(snapshots), 'algorithm': 'monte_carlo_control'}
    for i, (w, b) in enumerate(export(net)):
        output[f'w{i}'] = w
        output[f'b{i}'] = b
    args.model.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.model, **output)
    with torch.no_grad():
        v = net(torch.from_numpy(example[:, 2:])).flatten().numpy()
    np.testing.assert_allclose(Policy(args.model).values(example),
                               example[:, 0] + GAMMA * example[:, 1] * v, atol=1e-5)
    args.log.parent.mkdir(parents=True, exist_ok=True)
    args.log.write_text(json.dumps(history, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--seed', type=int, default=220000)
    parser.add_argument('--rounds', type=int, default=1100)
    parser.add_argument('--iterations', type=int, default=26)
    parser.add_argument('--average', type=int, default=4)
    parser.add_argument('--workers', type=int, default=5)
    parser.add_argument('--model', type=Path, default=MODEL)
    parser.add_argument('--log', type=Path, default=Path('logs/redvine/returns.json'))
    args = parser.parse_args()
    if min(args.iterations, args.workers, args.rounds, args.average) < 1:
        parser.error("Training counts must be positive")
    train(args)
