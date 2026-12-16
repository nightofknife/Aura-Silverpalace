"""Fit local ground dynamics and braking from labeled controller episodes.

Training only uses PyTorch. Runtime inference uses numpy with non-pickled weights.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.silver_drive_dataset import read_episode
from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.ground_response import (
    FORMAT,
    DIMS,
    SCALE,
    History,
    GroundResponse,
    local,
    aligned,
    stop_features,
    action_features,
    reflect,
)


@dataclass
class Example:
    episode: str
    item: tuple
    y: tuple
    baseline: tuple
    weight: float
    category: str
    horizon: float
    gait: str


def _same(c, d):
    return (
        c is not None
        and d is not None
        and c.jump_id is None
        and d.jump_id is None
        and not (c.look_pitch or c.look_yaw or d.look_pitch or d.look_yaw)
        and (c.axes, c.gait, c.sprint) == (d.axes, d.gait, d.sprint)
    )


def _delta(a, b):
    p, q = a["pose"], b["pose"]
    return local(p["yaw"], *(y - x for x, y in zip(p["feet_xyz_cm"][:2], q["feet_xyz_cm"][:2])))


def samples(path):
    head, frames, _ = read_episode(path)
    decisions = {}
    for line in path.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        if row["kind"] == "decision" and row["status"] == "accepted":
            decisions[row["based_on"]] = Drive(**row["command"])
    eid = head["episode"]
    history = History()
    actions, states, usable, observations = [], [], [], []
    for r in frames:
        s = r["state"]
        sample = s["sample"]
        c = decisions.get(sample["seq"])
        if r["phase"] == "coast":
            c = Drive()
        allowed = (
            s["quality"] == "ready"
            and not sample["reset"]
            and not sample.get("duplicate")
            and (s["control"] or {}).get("can_move") is True
            and (s["world"] or {}).get("map_id") == "SP_OW_Main"
            and (s["support"] or {}).get("grounded")
            and not s["command"]["jump_requested"]
            and s["velocity"]["source"] == "game"
        )
        if not allowed:
            history = History()
        snap = history.observe(s) if allowed else None
        ok = (
            snap is not None and r["usable"] and not r["overlaps_input"] and r["phase"] in ("active", "coast")
        )
        usable.append(ok)
        observations.append(snap)
        states.append(s)
        actions.append(c)
    motion, stops = [], []
    for i, (a, st, c) in enumerate(zip(states, observations, actions)):
        if not usable[i] or c is None or c.jump_id is not None or c.look_yaw or c.look_pitch:
            continue
        moving = bool(c.forward or c.right)
        held = bool(st.forward or st.right)
        if not moving and st.speed < 5 and not held:
            continue
        # Full remaining coast only when the controller leaves both axes
        # neutral through the measured stop. Never include later corrections.
        if not moving and c.gait == "keep" and st.speed >= 5:
            for j in range(i + 1, len(states)):
                if not _same(actions[j - 1], c) or observations[j] is None:
                    break
                b = states[j]
                if (
                    observations[j].ms - st.ms > 3400
                    or abs(b["pose"]["feet_xyz_cm"][2] - a["pose"]["feet_xyz_cm"][2]) > 20
                ):
                    break
                if b["stationary"] and usable[j]:
                    item = stop_features(st)
                    delta = _delta(a, b)
                    stops.append(
                        Example(
                            eid,
                            item,
                            delta,
                            (st.vx, st.vy),
                            11.0 if held else 1.0,
                            "release" if held else "coast",
                            0.0,
                            st.gait,
                        )
                    )
                    break
        # Counterfactuals at runtime ask about keeping this action. Discard
        # any training interval in which a different decision intervened.
        targets = {}
        for j in range(i + 1, len(states)):
            if not _same(actions[j - 1], c) or observations[j] is None:
                break
            dt = (observations[j].ms - st.ms) / 1000
            if dt > 0.33:
                break
            if not usable[j]:
                continue
            for horizon in (0.10, 0.20, 0.30):
                err = abs(horizon - dt)
                if err <= 0.030 and (horizon not in targets or targets[horizon][0] > err):
                    targets[horizon] = (err, j, dt)
        for _, j, dt in targets.values():
            b = states[j]
            item = action_features(st, c, dt)
            velocity = local(st.yaw, *b["velocity"]["xyz_cm_s"][:2])
            y = (*_delta(a, b), *velocity)
            straight = (st.vx * dt, st.vy * dt, st.vx, st.vy)
            ax, ay = c.axes
            changed = math.hypot(st.forward - ay, st.right - ax) > 0.35
            switch = c.gait in ("walk", "run") and c.gait != st.gait or c.sprint != st.shift
            category = (
                "switch"
                if switch
                else "turn"
                if moving and held and changed
                else "start"
                if moving and not held
                else "move"
                if moving
                else "coast"
            )
            weight = {"switch": 3.0, "turn": 5.0, "start": 2.0, "move": 1.0, "coast": 0.55}[category]
            motion.append(Example(eid, item, y, straight, weight, category, dt, st.gait))
    return {"stop": stops, "motion": motion}


def arrays(kind, examples):
    features, labels, weights = [], [], []
    for ex in examples:
        basis, x = ex.item
        f, r = aligned(basis, *ex.y[:2])
        if kind == "motion":
            vf, vr = aligned(basis, *ex.y[2:])
            target = [f / ex.horizon / SCALE, r / ex.horizon / SCALE, vf / SCALE, vr / SCALE]
        else:
            target = [f / 150, r / 150]
        features.append(x)
        labels.append(target)
        weights.append(ex.weight)
    x, y, w = (np.asarray(a, dtype=np.float32) for a in (features, labels, weights))
    reflected = y.copy()
    reflected[:, 1::2] *= -1
    return np.concatenate([x, reflect(x, kind)]), np.concatenate([y, reflected]), np.tile(w, 2)[:, None]


def fit(kind, samples, val, *, seed, epochs):
    import torch
    from torch import nn

    torch.manual_seed(seed)
    x, y, w = map(torch.from_numpy, arrays(kind, samples))
    xv, yv, wv = map(torch.from_numpy, arrays(kind, val))
    n, k = DIMS[kind]
    net = nn.Sequential(nn.Linear(n, 48), nn.Tanh(), nn.Linear(48, 32), nn.Tanh(), nn.Linear(32, k))
    opt = torch.optim.AdamW(net.parameters(), lr=0.003, weight_decay=0.003)
    objective = nn.SmoothL1Loss(beta=0.12, reduction="none")
    best, score, chosen = None, math.inf, 0
    for epoch in range(epochs):
        ids = torch.randperm(len(x))
        for b in ids.split(384):
            loss = (objective(net(x[b]), y[b]) * w[b]).mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        with torch.no_grad():
            err = float((objective(net(xv), yv) * wv).mean())
            if err < score:
                score, chosen = err, epoch + 1
                best = [
                    p.detach().numpy().copy()
                    for layer in net
                    if isinstance(layer, nn.Linear)
                    for p in (layer.weight.T.contiguous(), layer.bias)
                ]
            if epoch + 1 - chosen >= 26:
                break
    if best is None:
        raise ValueError("Nonfinite fit")
    return best, chosen


def evaluate(model, kind, group, train):
    if not group:
        return {}
    pred = model.batch(kind, [e.item for e in group])[0]
    raw = np.array([e.y for e in group])
    baseline = np.array([e.baseline for e in group])
    if kind == "motion":
        pred[:, :2] *= np.array([e.horizon for e in group])[:, None] * SCALE
        pred[:, 2:] *= SCALE
    else:
        pred *= 150.0
        # Least-squares stopping time for each gait from training runs only.
        for gait in ("walk", "run", "sprint"):
            records = [e for e in train if e.gait == gait]
            scale = sum(np.dot(e.baseline, e.y) * e.weight for e in records) / max(
                1.0, sum(np.dot(e.baseline, e.baseline) * e.weight for e in records)
            )
            baseline[[i for i, e in enumerate(group) if e.gait == gait]] *= scale

    def metric(err):
        val = np.linalg.norm(err, axis=1)
        return {"mean": round(float(np.mean(val)), 3), "p90": round(float(np.percentile(val, 90)), 3)}

    def stats(ids):
        stat = {"n": int(ids.sum())}
        for name, estimate in (("network", pred), ("baseline", baseline)):
            err = estimate[ids] - raw[ids]
            stat[name + "_cm"] = metric(err[:, :2])
            if kind == "motion":
                stat[name + "_cm_s"] = metric(err[:, 2:])
        return stat

    out = {"overall": stats(np.ones(len(group), dtype=bool))}
    for c in sorted(set(e.category for e in group)):
        out[c] = stats(np.array([e.category == c for e in group]))
    return out


def load_groups(manifest):
    """Keep whole episodes together and reject reused or modified data before fitting."""
    spec = json.loads(manifest.read_text("utf8"))
    groups = {split: {"stop": [], "motion": []} for split in ("train", "validation", "test")}
    seen = set()
    digest = hashlib.sha256()
    for row in spec["episodes"]:
        if row["split"] not in groups:
            raise ValueError("Unknown episode split")
        path = manifest.parent / row["path"]
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        if row["sha256"] != h:
            raise ValueError(f"Episode changed: {path.name}")
        eid = json.loads(path.read_text("utf8").splitlines()[0])["episode"]
        if eid in seen or eid != row["episode"]:
            raise ValueError("Duplicate or mismatched episode")
        seen.add(eid)
        digest.update((row["split"] + h).encode())
        data = samples(path)
        for kind in data:
            groups[row["split"]][kind].extend(data[kind])
    if any(not examples for split in groups.values() for examples in split.values()):
        raise ValueError("Need distinct train, validation and test observations")
    runs = {s: sum(r["split"] == s for r in spec["episodes"]) for s in groups}
    return groups, runs, digest.hexdigest()[:12]


def train(manifest, output, report, *, members=4, epochs=150, seed=451):
    if not 1 <= members <= 8 or not 1 <= epochs <= 600:
        raise ValueError("Expected 1–8 models and 1–600 epochs")
    if output.resolve() == report.resolve() or output.exists() or report.exists():
        raise FileExistsError("Choose two distinct unused paths for weights and metrics")
    import torch

    torch.set_num_threads(1)
    groups, runs, tag = load_groups(manifest)
    weights = {"format": FORMAT, "name": tag}
    stats = dict(
        name=tag,
        seed=seed,
        epochs=epochs,
        members=members,
        torch=str(torch.__version__),
        runs=runs,
        counts={s: {k: len(v) for k, v in group.items()} for s, group in groups.items()},
    )
    print(json.dumps(stats), flush=True)
    for kind in ("stop", "motion"):
        tr, va = groups["train"][kind], groups["validation"][kind]
        weights[kind + "_count"] = members
        stats[kind] = {"best_epochs": []}
        for i in range(members):
            params, best_epoch = fit(kind, tr, va, seed=seed + i, epochs=epochs)
            stats[kind]["best_epochs"].append(best_epoch)
            for k, p in enumerate(params):
                weights[f"{kind}_{i}_{k}"] = p
            print(kind, i, best_epoch, flush=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    report.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as f:
        np.savez_compressed(f, **weights)
    model = GroundResponse(output)
    for kind in ("stop", "motion"):
        stats[kind]["test"] = evaluate(model, kind, groups["test"][kind], groups["train"][kind])
        print(kind, stats[kind]["test"], flush=True)
    stats["weights_sha256"] = hashlib.sha256(output.read_bytes()).hexdigest()
    with report.open("x", encoding="utf8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
        f.write("\n")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="按整次运行划分并训练角色移动模型")
    cli.add_argument("manifest", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("report", type=Path)
    cli.add_argument("--members", type=int, default=4)
    cli.add_argument("--epochs", type=int, default=150)
    cli.add_argument("--seed", type=int, default=451)
    args = cli.parse_args()
    train(args.manifest, args.output, args.report, members=args.members, epochs=args.epochs, seed=args.seed)
