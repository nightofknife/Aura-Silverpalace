"""On-policy actor-critic training with role-balanced and hard-start batches.

Only the trainer imports torch. C++ policy sampling and NumPy inference share
the exported weights. The actor sees the public prefix only; labels and seeds
are supplied after an episode and never enter the Transformer.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
import sys

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint
from tools.red_vine_native import arena


class PolicyValue(nn.Module):
    """Single pre-normalized self-attention block and shared value/readout."""

    def __init__(self):
        super().__init__()
        d = arena.DIM
        self.kind = nn.Embedding(32, d)
        self.item = nn.Embedding(128, d, padding_idx=0)
        self.other = nn.Embedding(128, d, padding_idx=0)
        self.numeric = nn.Linear(arena.WIDTH - 4, d, bias=False)
        self.qkv = nn.Linear(d, d * 3, bias=False)
        self.combine = nn.Linear(d, d, bias=False)
        self.up = nn.Linear(d, d * 2, bias=False)
        self.down = nn.Linear(d * 2, d, bias=False)
        self.output = nn.Linear(d, 3)
        with torch.no_grad():
            for emb in (self.kind, self.item, self.other):
                emb.weight.mul_(0.18)
            self.output.bias.copy_(torch.tensor([0.0, -2.3, 0.7]))
            self.output.weight[0].mul_(0.01)

    @staticmethod
    def norm(x):
        return x * torch.rsqrt(x.square().mean(-1, keepdim=True) + 1.0e-5)

    def forward(self, tokens, header):
        n, l, _ = tokens.shape
        kind, item, other = tokens[:, :, :3].long().unbind(-1)
        h = self.kind(kind) + self.item(item) + self.other(other) + self.numeric(tokens[:, :, 4:])
        q, k, v = self.qkv(self.norm(h)).view(n, l, 3, 2, arena.DIM // 2).permute(2, 0, 3, 1, 4).unbind(0)
        positions = torch.arange(l, device=tokens.device).view(1, -1)
        valid = positions < header[:, 0:1]
        y = F.scaled_dot_product_attention(q, k, v, attn_mask=valid[:, None, None, :])
        h = h + self.combine(y.transpose(1, 2).reshape(n, l, arena.DIM))
        h = h + self.down(F.relu(self.up(self.norm(h))))
        result = self.output(h)
        mask = valid & (positions >= header[:, 1:2])
        raw = (result[:, :, 0] + tokens[:, :, 3]).masked_fill(~mask, -1e9)
        return raw, result[:, 0, 1], result[:, 0, 2]

    def parts(self):
        return (
            self.kind.weight,
            self.item.weight,
            self.other.weight,
            self.numeric.weight.T,
            self.qkv.weight.T,
            self.combine.weight.T,
            self.up.weight.T,
            self.down.weight.T,
            self.output.weight,
            self.output.bias,
        )

    @torch.no_grad()
    def export(self):
        w = torch.cat([p.reshape(-1) for p in self.parts()]).cpu().numpy()
        if w.size != arena.ATTENTION_SIZE:
            raise ValueError("Unexpected parameter count")
        return w

    @torch.no_grad()
    def restore(self, weights):
        start = 0
        for p in self.parts():
            p.copy_(torch.as_tensor(weights[start : start + p.numel()]).view_as(p))
            start += p.numel()
        if start != weights.size:
            raise ValueError("Unexpected parameter count")


def update(model, opt, rows, args):
    x = torch.as_tensor(rows, device=args.device)
    h = x[:, 0]
    # An episode contributes at most quota uniform samples. Correct for the
    # uneven number of steps. Normalize advantage once, prior to PPO epochs.
    repeat = h[:, 12].clamp(max=10)
    repeat = repeat / repeat.mean()
    failure = h[:, 9]
    risk = h[:, 6].sigmoid()
    adv = (risk - failure) * args.gamma ** h[:, 11] + args.score_weight * (h[:, 10] - h[:, 7]).clamp(
        -2.0, 2.0
    )
    adv = (adv - adv.mean()) / (adv.std(unbiased=False) + 1.0e-4)
    logs = []
    for _ in range(args.epochs):
        for idx in torch.randperm(len(x), device=x.device).split(args.minibatch):
            sample = x[idx]
            head = sample[:, 0]
            actions = (head[:, 1] + head[:, 2]).long()
            prior = head[:, 5]
            logits, risk_out, value = model(sample[:, 1:], head)
            lp = F.log_softmax(logits / head[:, 8:9], dim=-1)
            current = lp.gather(1, actions[:, None])[:, 0]
            log_ratio = current - prior
            ratio = log_ratio.clamp(-8.0, 8.0).exp()
            w = repeat[idx]
            advantage = adv[idx]
            actor = -torch.minimum(ratio * advantage, ratio.clamp(0.8, 1.2) * advantage)
            critic = F.binary_cross_entropy_with_logits(risk_out, head[:, 9], reduction="none")
            score = F.smooth_l1_loss(value, head[:, 10], reduction="none")
            entropy = -(lp.exp() * lp).sum(-1)
            loss = (w * (actor + 0.6 * critic + 0.25 * score - args.entropy * entropy)).mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
            opt.step()
            logs.append(
                torch.stack(
                    [
                        actor.mean(),
                        critic.mean(),
                        score.mean(),
                        entropy.mean(),
                        ((ratio - 1) - log_ratio).mean(),
                    ]
                ).detach()
            )
    return torch.stack(logs).mean(0).cpu().numpy()


def collect(base, strategy, model, jobs, step, args, temperature):
    weights = arena.pack(base, strategy, model.export())
    stats, points, rows = arena.run(
        weights, jobs, args.workers, key=step, temperature=temperature, quota=args.quota
    )
    keep = rows[:, :, 0, 0] > 0
    length = int(rows[:, :, 0, 0].max()) + 1
    return stats, points, rows[:, :, :length, :][keep]


def dev_metrics(weights, jobs, workers):
    s, pt, _ = arena.run(weights, jobs, workers)
    return dict(
        wins=int(s[:, 1].sum()),
        n=len(s),
        median=int(np.median(pt[:, 0])),
        mean=int(pt[:, 0].mean()),
        log_mean=float(np.log1p(pt[:, 0]).mean()),
        levels={str(k): int(s[jobs[:, 0] == k, 1].sum()) for k in sorted(set(jobs[:, 0]))},
        actions=s[:, 2:12].mean(0).round(3).tolist(),
    )


def train(args):
    torch.set_num_threads(1)
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    net = joint.JointPolicy(args.base).net
    base = dict(np.load(args.base, allow_pickle=False))
    strategy = base.get("strategy")
    if args.strategy:
        source = np.load(args.strategy, allow_pickle=False)
        if isinstance(source, np.lib.npyio.NpzFile):
            with source:
                from tools.red_vine_checkpoint import trunk, encoded

                if source["base"].item() != sha256(encoded(trunk(base))).hexdigest():
                    raise ValueError("Strategy trained on another base")
                strategy = source["params"]
        else:
            strategy = source
    if strategy is None:
        raise ValueError("Specify a sparse strategy when starting from a V2 trunk")
    strategy = strategy[: arena.RESIDUAL_SIZE].astype(np.float32)
    model = PolicyValue()
    if "attention" in base:
        model.restore(base["attention"])
        # Warm-start the actual deployed actor, including the fitted residual
        # scale. Search is evaluated separately and is never used inside PPO.
        with torch.no_grad():
            model.output.weight[0].mul_(float(base["gain"]))
            model.output.bias[0].mul_(float(base["gain"]))
        base.pop("search", None)
    model = model.to(args.device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, eps=1e-6, weight_decay=0.005)
    rooms = sorted(joint.ROOMS)
    levels = rooms + [108, 201, 202, 203, 203, 203, 403, 503, 603]
    dev = np.array([(lv, args.dev_seed + i) for i, lv in enumerate(rooms * args.runs)], np.int32)
    args.out.mkdir(parents=True, exist_ok=True)
    failures = []
    start = monotonic()
    with (args.out / "history.jsonl").open("x", encoding="utf8") as f:
        (args.out / "config.json").write_text(
            json.dumps(vars(args), default=str, indent=2), encoding="utf8"
        )
        print(
            "device", args.device, "actor-critic", sum(x.numel() for x in model.parameters()), flush=True
        )
        for i in range(args.steps + 1):
            metrics = {}
            if i:
                seeds = np.arange(args.batch) + args.seed + (i - 1) * args.batch
                jobs = np.column_stack((rng.choice(levels, size=args.batch), seeds))
                k = min(len(failures), int(args.batch * args.replay))
                if k:
                    jobs[:k] = np.array(failures)[rng.choice(len(failures), size=k, replace=False)]
                temp = args.temp + (args.end_temp - args.temp) * i / args.steps
                stats, pt, rows = collect(net, strategy, model, jobs, i, args, temp)
                failures.extend(jobs[k:][stats[k:, 1] == 0].tolist())
                failures = failures[-8192:]
                opt.param_groups[0]["lr"] = (
                    args.lr * min(1.0, 0.15 + i / 30.0) * (1.0 - 0.8 * i / args.steps)
                )
                losses = update(model, opt, rows, args)
                metrics = dict(
                    train_wins=int(stats[:, 1].sum()),
                    rows=len(rows),
                    replay=k,
                    temp=temp,
                    metrics=losses.tolist(),
                )
            if i % args.check == 0 or i == args.steps:
                att = model.export()
                weights = arena.pack(net, strategy, att)
                result = dev_metrics(weights, dev, args.workers)
                metrics["dev"] = result
                print(
                    i,
                    round(monotonic() - start, 2),
                    result["wins"],
                    result["n"],
                    result["median"],
                    list(result["levels"].values())[8:11],
                    metrics.get("metrics", []),
                    flush=True,
                )
                np.savez_compressed(
                    args.out / f"step{i}.npz",
                    **{
                        **base,
                        "version": arena.VERSION,
                        "strategy": strategy,
                        "attention": att,
                        "gain": np.float32(1.0),
                    },
                )
            print(
                json.dumps(dict(step=i, time=round(monotonic() - start, 3), **metrics)),
                file=f,
                flush=True,
            )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--strategy", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    p.add_argument("--workers", type=int, default=12)
    p.add_argument("--seed", type=int, default=60000000)
    p.add_argument("--dev-seed", type=int, default=69000000)
    p.add_argument("--steps", type=int, default=2000)
    p.add_argument("--batch", type=int, default=128)
    p.add_argument("--quota", type=int, default=40)
    p.add_argument("--temp", type=float, default=0.7)
    p.add_argument("--end-temp", type=float, default=0.3)
    p.add_argument("--gamma", type=float, default=0.975)
    p.add_argument("--minibatch", type=int, default=1024)
    p.add_argument("--epochs", type=int, default=2)
    p.add_argument("--check", type=int, default=100)
    p.add_argument("--runs", type=int, default=64)
    p.add_argument("--replay", type=float, default=0.15)
    p.add_argument("--lr", type=float, default=0.0007)
    p.add_argument("--score-weight", type=float, default=0.014)
    p.add_argument("--entropy", type=float, default=0.001)
    args = p.parse_args()
    if (
        min(
            args.temp,
            args.end_temp,
            args.minibatch,
            args.batch,
            args.runs,
            args.steps,
            args.epochs,
            args.quota,
            args.check,
            args.workers,
            args.lr,
        )
        <= 0
        or not 0 <= args.replay < 1
    ):
        p.error("Invalid training arguments")
    train(args)
