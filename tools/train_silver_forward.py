"""Train the forward-only action model offline on route rollouts and synthetic perturbations."""

from __future__ import annotations
import argparse
import json
import sys
import hashlib
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# ruff: noqa: E402
from plans.silver_city.src.services.drive_look import PROFILE, model_calibration
from plans.silver_city.src.services.forward_actor import FEATURES, FORMAT, HEADS, INDICES, WIDTH, ForwardActor
from tools.silver_forward_teacher import targets


def synthetic(count, seed):
    rng = np.random.default_rng(seed)

    def u():
        return rng.random(count)

    def g():
        return rng.normal(size=count)

    v = {}
    # Mix arbitrary alignment, near-straight travel, approach to changes in grade,
    # release timing and target tracking. Units are identical to ForwardWindow.
    d = np.where(u() < 0.38, rng.uniform(15, 385, count), rng.uniform(210, 3000, count))
    d = np.where(u() < 0.16, rng.uniform(55, 128, count), d)
    clear = np.minimum(d, np.where(u() < 0.46, d, u() * 2300))
    v["dist"] = np.minimum(1.0, d / 500)
    v["remaining"] = np.minimum(1.0, d / 200)
    v["clear"] = np.minimum(1.0, clear / 2000)
    v["turn_3"] = np.where(clear < 310, u() ** 1.5, u() * 0.09)
    v["turn_6"] = np.where(clear < 600, np.maximum(v["turn_3"], u() ** 1.7), v["turn_3"])
    v["off_path"] = np.clip(g() * 0.25, -1, 1)
    v["held"] = u() > 0.26
    v["walking"] = u() < 0.38
    v["shift"] = (u() < 0.26) & ~v["walking"] & v["held"]
    v["sprinting"] = v["shift"] & (u() < 0.85)
    v["speed"] = np.clip(
        np.where(v["sprinting"], 1, np.where(v["walking"], 0.215, 0.643)) * np.where(v["held"], 1, 0.0)
        + g() * 0.13,
        0,
        1.12,
    )
    v["velocity_f"] = v["speed"] * np.cos(g() * 0.11)
    v["velocity_r"] = v["speed"] * np.sin(g() * 0.11)
    ang = np.where(v["held"], 0.15 * g(), g() * 2)
    v["heading_f"], v["heading_r"] = np.cos(ang), np.sin(ang)
    near = np.where(u() < 0.20, g() * 1.25, np.where(u() < 0.7, g() * 0.28, g() * 0.035))
    v["near"] = near.clip(-2, 2)
    v["middle"] = (near + g() * 0.24).clip(-2, 2)
    v["far"] = (v["middle"] + g() * 0.21).clip(-2, 2)
    v["gait_time"] = np.minimum(u() * 1.6, 1)
    v["can_sprint"] = u() > 0.27
    h = np.where(u() < 0.4, 0.0, g() * 0.32).clip(-0.95, 0.95)
    v["slope_near"] = h
    v["slope_middle"] = h + g() * 0.07
    v["slope_far"] = h + g() * 0.16
    v["pitch"] = np.where(u() < 0.6, h - 11 / 45 + g() * 0.085, g() * 0.47).clip(-1.22, 0.64)
    v["yaw_rate"] = (g() * 0.58).clip(-1.45, 1.45)
    v["pitch_rate"] = (g() * 0.47).clip(-1.45, 1.45)
    v["aim_weight"] = np.where(u() < 0.6, 0.0, np.minimum(u() * 1.7, 1))
    v["aim_only"] = (v["aim_weight"] == 1.0) & (u() > 0.24)
    v["aim_pitch"] = np.where(v["aim_weight"] > 0, g() * np.where(u() > 0.45, 0.095, 0.82), 0.0).clip(-2, 2)
    v["aim_yaw"] = np.where(v["aim_weight"] > 0, g() * np.where(u() > 0.45, 0.095, 0.82), 0.0).clip(-2, 2)
    room = np.where(u() < 0.42, u() * 1250.0, u() * 2300)
    v["sprint_room"] = np.minimum(1.0, np.minimum(room, d) / 2000.0)
    v["run_exit"] = (room < d) & (u() < 0.56)
    v["input_time"] = np.minimum(u() * 1.3, 1.0)
    # Real cap changes can lag behind Shift. Include samples where the
    # observed speed still calls for braking even after the key is up.
    lingering = (u() < 0.1) & v["held"] & ~v["walking"] & ~v["shift"]
    v["sprinting"] |= lingering
    v["speed"] = np.where(lingering, rng.uniform(0.79, 1.01, count), v["speed"])
    slip = g() * 0.1
    v["velocity_f"] = np.where(lingering, v["speed"] * np.cos(slip), v["velocity_f"])
    v["velocity_r"] = np.where(lingering, v["speed"] * np.sin(slip), v["velocity_r"])
    return np.column_stack([v[k] for k in FEATURES]).astype("float32")


def collect(files, n, seed):
    seen = set()
    parts = [synthetic(n, seed)]
    for path in files:
        with np.load(path, allow_pickle=False) as f:
            if (
                str(f["split"]) != "train"
                or str(f["source"]) != "pc_look"
                or int(f["seed"]) in seen
                or tuple(f["features"]) != FEATURES
                or not np.isfinite(f["x"]).all()
            ):
                raise ValueError("Expected a distinct, compatible training rollout set")
            seen.add(int(f["seed"]))
            parts.append(f["x"])
    return np.concatenate(parts).astype("float32")


def train(x, seed, epochs, device, *, walk_release_cm, camera_source=None):
    import torch
    from torch import nn
    from torch.nn import functional as F

    torch.manual_seed(seed)
    torch.set_num_threads(4)
    dev = torch.device(device)
    labels = targets(x, walk_release_cm=walk_release_cm)
    profile = camera_source.look_profile if camera_source is not None else PROFILE
    params = dict(features=np.array(FEATURES), format=FORMAT, **model_calibration(profile))
    for idx, (name, (columns, output)) in enumerate(HEADS.items()):
        if camera_source is not None and name != "gait":
            params[name + "_features"] = np.array(columns)
            for i, (w, b) in enumerate(camera_source.layers[name]):
                params[f"{name}_w{i}"] = w
                params[f"{name}_b{i}"] = b
            continue
        t = time.perf_counter()
        data = torch.tensor(x[:, INDICES[name]], device=dev)
        y = torch.tensor(labels[idx], device=dev)
        net = nn.Sequential(
            nn.Linear(len(columns), WIDTH),
            nn.ReLU(),
            nn.Linear(WIDTH, WIDTH),
            nn.ReLU(),
            nn.Linear(WIDTH, output),
        ).to(dev)
        opt = torch.optim.AdamW(net.parameters(), lr=0.005, weight_decay=0.00025)
        lr = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs, eta_min=0.00012)
        weights = torch.tensor([1.45, 1.0, 1.0, 1.9], device=dev)
        for _ in range(epochs):
            net.train()
            for j in torch.randperm(len(x), device=dev).split(3072):
                pred = net(data[j])
                actual = y[j]
                if output == 1:
                    error = pred[:, 0] - actual
                    loss = ((1.0 + 2.0 * (actual.abs() < 0.35)) * error.square()).mean()
                else:
                    loss = F.cross_entropy(pred, actual, weight=weights)
                opt.zero_grad(set_to_none=True)
                loss.backward()
                opt.step()
            lr.step()
        net.eval()
        with torch.no_grad():
            score = net(data)
            err = (
                (score.argmax(1) != y).float().mean()
                if output > 1
                else (score[:, 0].clamp(-1, 1) - y).abs().mean()
            )
        print(
            name,
            "training error",
            round(err.item(), 6),
            "seconds",
            round(time.perf_counter() - t, 2),
            flush=True,
        )
        params[name + "_features"] = np.array(columns)
        for i, layer in enumerate(net[::2]):
            params[f"{name}_w{i}"] = layer.weight.detach().cpu().numpy().T.copy()
            params[f"{name}_b{i}"] = layer.bias.detach().cpu().numpy()
    return params


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--examples", type=Path, nargs="+", required=True)
    cli.add_argument("--seed", type=int, default=917004)
    cli.add_argument("--synthetic", type=int, default=150000)
    cli.add_argument("--epochs", type=int, default=42)
    cli.add_argument("--walk-release-cm", type=float, default=96.0)
    cli.add_argument("--keep-camera", type=Path, help="Reuse validated camera heads, retrain gait only.")
    cli.add_argument("--device", default="cuda", choices=("cpu", "cuda"))
    args = cli.parse_args()
    if not 35 <= args.walk_release_cm <= 175 or args.epochs < 1 or args.synthetic < 0:
        cli.error("Invalid release distance or training budget")
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    x = collect(args.examples, args.synthetic, args.seed)
    print("training samples", len(x), "rollout sets", len(args.examples), flush=True)
    source = ForwardActor(args.keep_camera) if args.keep_camera else None
    params = train(
        x, args.seed, args.epochs, args.device, walk_release_cm=args.walk_release_cm, camera_source=source
    )
    with args.output.open("xb") as f:
        np.savez(f, **params)
    model = ForwardActor(args.output)
    val = synthetic(24000, args.seed + 121)
    gait, yaw, pitch = targets(val, walk_release_cm=args.walk_release_cm)
    score = model.predict(val)
    result = dict(
        name=model.name,
        examples=len(x),
        synthetic=args.synthetic,
        seed=args.seed,
        epochs=args.epochs,
        walk_release_cm=args.walk_release_cm,
        camera_source=source.name if source else None,
        source_files={
            p.name + "@" + p.parent.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in args.examples
        },
        synthetic_holdout=dict(
            gait_agreement=float(np.mean(score[:, :4].argmax(1) == gait)),
            yaw_mae=float(np.mean(abs(score[:, 4].clip(-1, 1) - yaw))),
            pitch_mae=float(np.mean(abs(score[:, 5].clip(-1, 1) - pitch))),
        ),
    )
    args.output.with_suffix(".json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
