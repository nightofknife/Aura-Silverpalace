"""Seeded offline evaluation across red-vine PVE levels.

Each (level, seed) starts a new game. All market decisions use the trained
actor. Python and C++ have distinct shuffles; compare seeds within one engine.
"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from plans.silver_city.src.services.red_vine.env import RoundEnv
from plans.silver_city.src.services.red_vine.policy import MODEL, Policy, greedy
from tools.red_vine_native.runtime import VERSION, play_net, rollout

MARKET = MODEL.with_name("red_vine_market.npz")


@lru_cache(maxsize=1)
def _market(path, digest):
    from plans.silver_city.src.services.red_vine.market import Market
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Market model changed during evaluation")
    return Market(path)


def _greedy(state):
    return greedy(state)


@lru_cache(maxsize=1)
def _policy(path, digest):
    if path is None:
        return _greedy
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Model changed during evaluation")
    return Policy(path)


def simulate(level, seed, decide, market=None):
    """Return one sample. Unsupported rules are never counted as a lost match."""
    run = Campaign(level, seed)
    rng = Random(f"red-vine-rounds:{seed}")
    record = dict(level=level, seed=seed, rounds=0, cleared=0, plays=0, discards=0)
    try:
        if market is None:
            market = _market(MARKET, sha256(MARKET.read_bytes()).hexdigest())
        while run.phase == "round":
            record["rounds"] += 1
            env = RoundEnv.from_campaign(run)
            env.reset(rng.getrandbits(64))
            while not env.done:
                s = market.use_seals(run, env)
                # A unified policy also needs the public inventory and
                # permanent-slot flags while comparing plays.
                if decide is market and hasattr(decide, "hands"):
                    action = decide.hands(s,run)[0][0].action
                else:
                    action = decide(s)
                s, _, _, info = env.step(action)
                record["plays" if action[0] == "play" else "discards"] += 1
            record.update(score=s.score, target=s.target)
            run.finish_round(s.score, s.hands, discards_left=s.discards, money=s.money,
                             deck=env.deck, jokers=s.jokers, levels=s.levels, held=s.hand, played=s.played)
            record["cleared"] += int(info["won"])
            if run.phase == "shop":
                market.build(run)
                run.next_round()
        if run.phase not in ("won", "lost"):
            raise RuntimeError(f"Unexpected phase {run.phase}")
        record["status"] = run.phase
        if run.phase == "lost":
            record["failure_round"] = run.round_index
    except Exception as exc:
        # Keep per-seed diagnostics. A broken worker/model still fails the CLI.
        unsupported = isinstance(exc, NotImplementedError) or (
            isinstance(exc, ValueError) and str(exc).startswith(("No supported play", "Unmodelled score effects"))
        )
        record.update(status="unsupported" if unsupported else "error",
                      stopped_at=run.round_index, phase=run.phase,
                      reason=f"{type(exc).__name__}: {exc}")
    return record


def _worker(job):
    level, seed, model, digest, market, market_hash = job
    return simulate(level, seed, _policy(model, digest), _market(market, market_hash))


def native_samples(jobs, workers, market):
    import numpy as np

    with np.load(market, allow_pickle=False) as ckpt:
        if (int(ckpt['version']) != VERSION or str(ckpt['algorithm']) != 'reinforce'
                or str(ckpt['play_sha256']) != jobs[0][3]):
            raise ValueError("Incompatible market checkpoint")
        weights = ckpt["weights"]
    stats, _ = rollout(play_net(), weights, [j[:2] for j in jobs], workers, False)
    rows = []
    for j, sample in zip(jobs, stats, strict=True):
        cleared, won, plays, discards, *counts = map(int, sample)
        row = dict(level=j[0], seed=j[1], rounds=int(sample[12]), cleared=cleared,
                   plays=plays, discards=discards, status="won" if won else "lost",
                   actions=counts[:8])
        if not won:
            row["failure_round"] = row['rounds']
        rows.append(row)
    return rows


def summarize(rows):
    counts = Counter(r["status"] for r in rows)
    finished = counts["won"] + counts["lost"]
    return {
        "attempts": len(rows), "won": counts["won"], "lost": counts["lost"],
        "unsupported": counts["unsupported"], "errors": counts["error"],
        "win_rate": counts["won"] / len(rows) if rows else None,
        "win_rate_finished": counts["won"] / finished if finished else None,
        "rounds": sum(r["rounds"] for r in rows),
        "cleared": sum(r["cleared"] for r in rows),
        "failure_rounds": dict(sorted(Counter(r["failure_round"] for r in rows
                                              if r["status"] == "lost").items())),
        "reasons": dict(Counter(r["reason"] for r in rows if "reason" in r)),
    }


def rate_interval(wins, n):
    """Wilson 95% interval, for independent seeds only."""
    if not n:
        return None
    z = 1.959964
    p = wins / n
    denom = 1 + z*z/n
    mid = (p + z*z/(2*n)) / denom
    half = z * ((p*(1-p) + z*z/(4*n))/n)**.5 / denom
    return [max(0., mid-half), min(1., mid+half)]


def evaluate(levels, seed, runs, workers, model=MODEL, independent=False, market=MARKET, native=False):
    if runs < 1 or workers < 1 or not levels or len(set(levels)) != len(levels) or not set(levels) <= ROOMS.keys():
        raise ValueError("Select unique levels and positive run/worker counts")
    digest = None if model is None else sha256(model.read_bytes()).hexdigest()
    market_hash = sha256(market.read_bytes()).hexdigest()
    jobs = [(level, seed + (k * len(levels) + idx if independent else k), model, digest, market, market_hash)
            for k in range(runs) for idx, level in enumerate(levels)]
    if native:
        if seed < 0 or seed + runs * len(levels) > 2**31:
            raise ValueError("Native evaluation needs non-negative 32-bit seeds")
        if model != MODEL:
            raise ValueError("Native evaluation requires the standard play network")
        rows = native_samples(jobs, workers, market)
    elif workers == 1:
        rows = list(map(_worker, jobs))
    else:
        with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
            rows = list(pool.map(_worker, jobs))
    summary = summarize(rows)
    if independent:
        summary["wilson_95"] = rate_interval(summary["won"], len(rows))
    if sha256(market.read_bytes()).hexdigest() != market_hash:
        raise ValueError("Market changed during evaluation")
    if model and sha256(model.read_bytes()).hexdigest() != digest:
        raise ValueError("Play model changed during evaluation")
    return {
        "source": "offline",
        "engine": "native" if native else "python",
        "policy": "greedy+market_rl" if model is None else "play_rl+market_rl",
        "market_sha256": market_hash,
        "model_sha256": digest,
        "first_seed": seed,
        "independent_seeds": independent,
        "runs_per_level": runs,
        "overall": summary,
        "roles": {role: summarize([r for r in rows if r["level"] // 100 == role])
                  for role in sorted({level // 100 for level in levels})},
        "levels": {level: {**summarize([r for r in rows if r["level"] == level]),
                           "rounds_in_level": len(ROOMS[level].targets)} for level in levels},
        "samples": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", type=int, choices=sorted(ROOMS), action="append",
                        help="Repeat to select multiple levels. Default: all 23 levels.")
    parser.add_argument("--seed", type=int, default=70000)
    parser.add_argument("--runs", type=int, default=10, help="Consecutive seeds per level")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--market", type=Path, default=MARKET)
    parser.add_argument("--native", action="store_true", help="Fast offline C++ simulation")
    parser.add_argument("--independent", action="store_true",
                        help="Give each run a distinct seed across all selected levels")
    parser.add_argument("--output", type=Path, help="Save the full JSON report, including per-run diagnostics")
    policies = parser.add_mutually_exclusive_group()
    policies.add_argument("--model", type=Path, default=MODEL)
    policies.add_argument("--greedy", action="store_true", help="Take the largest immediate score")
    args = parser.parse_args()
    if args.runs < 1 or args.workers < 1:
        parser.error("runs and workers must be positive")
    if args.output and args.output.suffix.lower() != ".json":
        parser.error("--output requires a .json path")
    report = evaluate(args.level or sorted(ROOMS), args.seed, args.runs, args.workers,
                      None if args.greedy else args.model, args.independent, args.market, args.native)
    data = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(data + "\n", encoding="utf-8")
        print(json.dumps(report["overall"], ensure_ascii=False))
    else:
        print(data)
    return int(report["overall"]["errors"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
