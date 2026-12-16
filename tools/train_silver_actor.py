"""Bootstrap the PC action policy from synthetic local maneuvers. No game session needed."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.ground_actor import (  # noqa: E402
    FEATURES,
    FORMAT,
    SIZES,
    WEIGHTS,
    GroundActor,
)


def examples(rng, n):
    """Imitation targets for a first keyboard policy, not measurements of game dynamics."""
    pi = np.pi

    def random():
        return rng.random(n)

    def noise():
        return rng.standard_normal(n)

    def pick(values):
        return rng.choice(values, n)

    # Draw turns, departures, angular camera offsets and ordinary sustained motion.
    old = np.where(random() < 0.23, 0, pick(np.arange(8))) * pi / 4
    target = old + np.where(random() < 0.48, noise() * 0.12, pick(np.arange(8)) * pi / 4 + noise() * 0.39)
    angle = old + np.where(random() < 0.73, noise() * 0.13, noise() * 0.99)
    body = angle + noise() * 0.47
    d = np.where(random() < 0.63, random() * 560 + 26, random() * 1920 + 45)
    radius = pick([20.0, 35.0, 45.0, 60.0, 90.0, 120.0])
    d = np.maximum(d, radius + 2)
    outgoing = target + pick(np.arange(8)) * pi / 4 + noise() * 0.18
    has_next = random() < 0.66
    length = has_next * (random() * 785 + 85)
    planned = outgoing - target + noise() * np.minimum(0.35, 62 / d)
    bend = np.cos(planned)
    room = d + np.where(bend > np.cos(pi / 15), length, 0)
    rest = random() < 0.13
    walk = random() < 0.21
    sprint = (random() < 0.15) & ~walk & ~rest
    run = ~(walk | sprint)
    shift = sprint & (random() < 0.84)
    speed = (
        np.clip(1.19 + noise() * 0.49, 0.04, 1) * np.select([walk, sprint], [150.0, 701.0], 450.0) * (~rest)
    )
    vf, vr = np.cos(angle) * speed, np.sin(angle) * speed
    pressed = ~rest & (random() < 0.94)
    hp, age = random(), random() * 2
    look = random() < 0.82
    fast = random() < 0.48
    still = random() < 0.035
    inputs = dict(
        target_f=np.cos(target) * (~still),
        target_r=np.sin(target) * (~still),
        distance=d / 1000,
        radius=radius / 100,
        next_f=np.cos(outgoing) * has_next,
        next_r=np.sin(outgoing) * has_next,
        next_distance=length / 1000,
        clear_length=room.clip(max=2000) / 1000,
        body_f=np.cos(body),
        body_r=np.sin(body),
        velocity_f=vf / 700,
        velocity_r=vr / 700,
        prev_vf=(vf + noise() * 33) / 700,
        prev_vr=(vr + noise() * 33) / 700,
        held_f=pressed * np.cos(old),
        held_r=pressed * np.sin(old),
        shift=shift,
        walk=walk,
        run=run,
        sprint=sprint,
        held_time=hp * pressed,
        gait_time=age,
        can_turn=look,
        allow_sprint=fast,
        turn_cos=bend * has_next,
        turn_sin=np.sin(planned) * has_next,
    )
    x = np.stack([inputs[k] for k in FEATURES], axis=1).astype("f")
    return x, *targets(x)


def targets(x):
    """Generate offline demonstration actions. Never called by the deployed policy."""
    v = dict(zip(FEATURES, x.T, strict=True))
    target = np.arctan2(v["target_r"], v["target_f"])
    d = v["distance"] * 1000
    still = np.hypot(v["target_f"], v["target_r"]) < 0.1
    old = np.arctan2(v["held_r"], v["held_f"])
    pressed = np.hypot(v["held_f"], v["held_r"]) > 0.5
    vf, vr = v["velocity_f"] * 700, v["velocity_r"] * 700
    side = vr * np.cos(target) - vf * np.sin(target)
    aim = target - np.arctan2(0.155 * side, np.clip(d, 140, 420))
    sectors = np.arange(8) * np.pi / 4
    utility = np.cos(aim[:, None] - sectors) + 0.055 * pressed[:, None] * np.isclose(
        np.cos(old[:, None] - sectors), 1
    )
    choice = utility.argmax(1)
    turn = (np.sin(aim - sectors[choice]) * 4.6).clip(-1, 1)
    age = v["gait_time"]
    walk, run, shift, fast = (v[k] > 0.5 for k in ("walk", "run", "shift", "allow_sprint"))
    # Use the actual route angle. A lateral miss can make a 90 degree turn
    # appear to be a reversal when looking only at the point straight ahead.
    back = (v["turn_cos"] < -0.68) & (v["next_distance"] < 0.44) & (d < 225)
    tight = (v["turn_cos"] < -0.22) & (v["next_distance"] < 0.245) & (d < 178)
    slow = ((back | tight) & (walk | (run & (age > 1.12) & (vf > 290) & (choice == 0)))) | (
        walk & (age < 1.1)
    )
    boost = (
        fast
        & ~slow
        & (choice == 0)
        & (v["clear_length"] > np.where(shift, 0.56, 0.82))
        & (shift | (run & (vf >= 355)))
    )
    gait = np.select([slow, boost], [0, 2], 1)
    return np.where(still, 0, choice + 1), gait, turn.astype("f")


def simulated_examples(path):
    with np.load(path, allow_pickle=False) as data:
        if (
            str(data["split"]) != "train"
            or str(data["source"]) != "pc_simulation"
            or tuple(data["features"]) != FEATURES
        ):
            raise ValueError("Need compatible offline training samples")
        x = data["x"]
        tested = data["refinements"]
        if x.ndim != 2 or x.shape[1] != len(FEATURES) or not np.isfinite(x).all():
            raise ValueError("Bad simulation inputs")
        if tested.ndim != 2 or tested.shape[1] != 4 or not np.isfinite(tested).all():
            raise ValueError("Bad simulated action comparisons")
    k, g, y = targets(x)
    accepted = tested[tested[:, 3] > 1.0]
    rows, keys, angles, _ = accepted.T
    if (
        np.any((rows < 0) | (rows >= len(x)) | (rows != np.floor(rows)))
        or np.any((keys < 1) | (keys > 8) | (keys != np.floor(keys)))
        or np.any(abs(angles) > 1.0)
    ):
        raise ValueError("Invalid simulated action")
    k[rows.astype(int)] = keys.astype(int)
    y[rows.astype(int)] = angles
    return (x, k, g, y), len(accepted)


def fit(dest, *, seed=1228, count=196608, epochs=42, rollouts=None):
    import torch
    import torch.nn.functional as F
    from torch import nn

    torch.set_num_threads(3)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    samples = examples(rng, count)
    improved = 0
    if rollouts is not None:
        simulated, improved = simulated_examples(rollouts)
        samples = tuple(np.concatenate([a, b]) for a, b in zip(samples, simulated))
    x, key, gait, yaw = (torch.as_tensor(a) for a in samples)
    total = len(x)
    model = nn.Sequential(
        nn.Linear(SIZES[0], SIZES[1]),
        nn.ReLU(),
        nn.Linear(SIZES[1], SIZES[2]),
        nn.ReLU(),
        nn.Linear(SIZES[2], SIZES[3]),
    )
    opt = torch.optim.AdamW(model.parameters(), lr=0.005, weight_decay=0.0003)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, epochs, eta_min=0.0004)
    for epoch in range(epochs):
        for idx in torch.randperm(total).split(2048 if rollouts else 1024):
            out = model(x[idx])
            k, g = key[idx], gait[idx]
            yd = out.gather(1, (11 + k.clamp(min=1)).unsqueeze(1)).squeeze(1)
            loss = (
                F.cross_entropy(out[:, :9], k)
                + F.cross_entropy(out[:, 9:12], g)
                + 1.55 * ((yd - yaw[idx]).square() * (k != 0)).mean()
            )
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        sched.step()
        if (epoch + 1) % 10 == 0:
            print(epoch + 1, round(loss.item(), 6), flush=True)
    data = {"format": FORMAT, "features": FEATURES}
    for i, layer in enumerate(model[::2]):
        data[f"w{i}"] = layer.weight.detach().numpy().T.copy()
        data[f"b{i}"] = layer.bias.detach().numpy()
    dest.parent.mkdir(exist_ok=True, parents=True)
    with dest.open("wb") as stream:
        np.savez_compressed(stream, **data)
    actor = GroundActor(dest)
    x, k, g, y = examples(np.random.default_rng(seed + 1), 32768)
    pred = actor.predict(x)
    assert np.max(np.abs(pred - model(torch.from_numpy(x)).detach().numpy())) < 0.0002
    valid = k != 0
    result = dict(
        name=actor.name,
        synthetic=count,
        simulation=total - count,
        relabelled=improved,
        seed=seed,
        count=total,
        epochs=epochs,
        validation=len(x),
        key_agreement=float((pred[:, :9].argmax(1) == k).mean()),
        gait_agreement=float((pred[:, 9:12].argmax(1) == g).mean()),
        yaw_mae_given_key=float(np.abs(pred[np.arange(len(x)), 11 + k].clip(-1, 1) - y)[valid].mean()),
    )
    print(json.dumps(result))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=WEIGHTS)
    parser.add_argument("--rollouts", type=Path, help="Training-only examples.npz from rollout_silver_actor")
    args = parser.parse_args()
    fit(args.output, rollouts=args.rollouts)
