"""Distil paired, public-state Monte Carlo comparisons into the same policy.

The training table keeps labels in a separate 48-float header. No deal seed,
hidden card, future shop or principal variation is a model input.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint
from tools.red_vine_native import arena


def generate(args):
    policy = joint.JointPolicy(args.base)
    if policy.packed is None:
        raise ValueError("Need a V3 policy")
    args.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)
    rooms = sorted(joint.ROOMS)
    hard = [108, 201, 201, 202, 202, 203, 203, 203, 303, 403, 503, 603]
    search = arena.search_config(args.search)
    if not any(search[:2]):
        raise ValueError("Rollout labels require a nonempty search")
    digest = sha256(args.base.read_bytes()).hexdigest()
    start = monotonic()
    total_games = total_rows = 0
    with (args.out / "generate.jsonl").open("x", encoding="utf8") as history:
        config = dict(vars(args), sha256=digest, search=search.tolist())
        (args.out / "sampling.json").write_text(
            json.dumps(config, indent=2, default=str), encoding="utf8"
        )
        for step in range(args.batches):
            seeds = args.seed + step * args.batch + np.arange(args.batch)
            levels = rng.choice(rooms + hard * 4, size=args.batch)
            jobs = np.column_stack((levels, seeds))
            s, _, samples = arena.run(
                policy.packed,
                jobs,
                args.workers,
                key=args.seed,
                quota=args.quota,
                gain=policy.gain,
                search=search,
            )
            total_games += len(jobs)
            rows = samples[samples[:, :, 0, 0] > 0]
            if not len(rows):
                continue
            h = rows[:, 0]
            valid = h[:, 14:38] > -50
            if not (
                (valid.sum(1) >= 2).all() and (h[np.arange(len(h)), 14 + h[:, 38].astype(int)] == 0).all()
            ):
                raise RuntimeError("Bad rollout labels")
            total_rows += len(rows)
            length = 1 + int(h[:, 0].max())
            path = args.out / f"batch-{step:05d}.npz"
            temp = path.with_suffix(".partial")
            with temp.open("wb") as f:
                np.savez_compressed(f, head=h, tokens=rows[:, 1:length].astype(np.float16))
            temp.replace(path)
            record = dict(
                batch=step,
                games=total_games,
                rows=total_rows,
                seconds=round(monotonic() - start, 2),
                wins=int(s[:, 1].sum()),
                shop=int((h[:, 3] == 0).sum()),
                samples=len(h),
                changed=int((h[:, 2] != h[:, 38]).sum()),
            )
            print(json.dumps(record), file=history, flush=True)
            if step % 10 == 0 or step + 1 == args.batches:
                print(record, flush=True)


def fit(args):
    """Fit utility *differences*. Unsearched actions retain the policy prior."""
    from copy import deepcopy
    import torch
    from torch.nn import functional as F
    from tools.train_red_vine_attention import PolicyValue

    torch.set_num_threads(1)
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    config = json.loads((args.samples / "sampling.json").read_text(encoding="utf8"))
    if config["sha256"] != sha256(args.base.read_bytes()).hexdigest():
        raise ValueError("Sampling policy differs from starting checkpoint")
    paths = sorted(args.samples.glob("batch-*.npz"))[: args.batches]
    if len(paths) < 2:
        raise ValueError("At least two completed training batches are required")
    args.out.mkdir(parents=True, exist_ok=True)
    with np.load(args.base, allow_pickle=False) as data:
        base = dict(data)
    model = PolicyValue()
    model.restore(base["attention"])
    with torch.no_grad():
        model.output.weight[0].mul_(float(base["gain"]))
        model.output.bias[0].mul_(float(base["gain"]))
    model.to(args.device)
    ref = deepcopy(model).requires_grad_(False)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.005)
    columns = torch.arange(arena.MAX_ACTIONS, device=args.device)

    def loss(tokens, header):
        first = header[:, 1:2].long()
        incumbent = header[:, 38:39].long()
        value = header[:, 14:38]
        positions = (columns + first).clamp(max=tokens.shape[1] - 1)
        baseline, risk0, score0 = ref(tokens, header)
        logits, risk, score = model(tokens, header)
        delta = (logits - baseline).gather(1, positions)
        relative = delta - delta.gather(1, incumbent)
        measured = (value > -50) & (columns != incumbent)
        valid = columns + first < header[:, 0:1]
        target = args.scale * value.clamp(-0.55, 0.55)
        # Paired differences use the same hypothetical worlds. Sampling
        # noise has zero mean before truncation, even on near ties.
        actor = ((relative - target).square() * measured).sum(1) / measured.sum(1).clamp_min(1)
        anchor = (delta.square() * valid).sum(1) / valid.sum(1)
        critic = F.binary_cross_entropy_with_logits(risk, header[:, 9], reduction="none")
        future = F.smooth_l1_loss(score, header[:, 10], reduction="none")
        regulation = (risk - risk0).square() + (score - score0).square()
        total = actor + args.anchor * anchor + 0.35 * critic + 0.15 * future + 0.05 * regulation
        corrected = (target.square() * measured).sum(1) / measured.sum(1).clamp_min(1) - actor
        metrics = torch.stack([total.mean(), corrected.mean(), critic.mean(), anchor.mean()])
        return total.mean(), metrics.detach()

    def epoch(paths, train):
        summaries = []
        for i in range(0, len(paths), 8):
            data = []
            for path in paths[i : i + 8]:
                with np.load(path, allow_pickle=False) as f:
                    h, tokens = f["head"], f["tokens"]
                data.append((h, tokens))
            length = max(t.shape[1] for h, t in data)
            rows = np.concatenate([h for h, t in data])
            padded = np.zeros((len(rows), length, arena.WIDTH), np.float16)
            offset = 0
            for h, t in data:
                padded[offset : offset + len(h), : t.shape[1]] = t
                offset += len(h)
            x = torch.as_tensor(padded, device=args.device).float()
            header = torch.as_tensor(rows, device=args.device)
            for idx in torch.randperm(len(rows), device=args.device).split(args.minibatch):
                with torch.set_grad_enabled(train):
                    total, summary = loss(x[idx], header[idx])
                if train:
                    opt.zero_grad(set_to_none=True)
                    total.backward()
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
                    opt.step()
                summaries.append((len(idx), summary))
        return (sum(n * s for n, s in summaries) / sum(n for n, s in summaries)).cpu().tolist()

    split = max(1, int(0.9 * len(paths)))
    training, held_out = paths[:split], paths[split:]
    start = monotonic()
    with (args.out / "history.jsonl").open("x", encoding="utf8") as history:
        details = dict(vars(args), files=len(paths), split=split)
        (args.out / "fit.json").write_text(json.dumps(details, indent=2, default=str), encoding="utf8")
        for i in range(args.epochs + 1):
            opt.param_groups[0]["lr"] = args.lr * (1 - 0.85 * i / args.epochs)
            rng.shuffle(training)
            train = epoch(training, True) if i else []
            val = epoch(held_out, False)
            entry = dict(epoch=i, seconds=round(monotonic() - start, 2), train=train, val=val)
            print(json.dumps(entry), file=history, flush=True)
            print(i, entry["seconds"], np.round(val, 5), flush=True)
            if i:
                updated = dict(base, attention=model.export(), gain=np.float32(1))
                updated.pop("search", None)
                np.savez_compressed(args.out / f"step{i}.npz", **updated)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=82000000)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--batch", type=int, default=256)
    parser.add_argument("--batches", type=int, default=150)
    parser.add_argument("--quota", type=int, default=12)
    parser.add_argument("--search", type=float, nargs=6, default=(6, 5, 5, 0.21, 0.25, 3))
    parser.add_argument("--samples", type=Path, help="Fit from this directory of completed comparisons")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--minibatch", type=int, default=512)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--scale", type=float, default=15.0)
    parser.add_argument("--anchor", type=float, default=0.12)
    parser.add_argument("--lr", type=float, default=0.00065)
    args = parser.parse_args()
    if min(args.batch, args.batches, args.quota, args.epochs, args.minibatch) < 1:
        parser.error("All batch sizes must be positive")
    if args.samples is None:
        generate(args)
    else:
        fit(args)


if __name__ == "__main__":
    main()
