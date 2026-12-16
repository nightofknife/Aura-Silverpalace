"""Train a recurrent PC steering policy from local XYZ polylines, without telemetry inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# ruff: noqa: E402
from plans.silver_city.src.services.drive_look import PROFILE, archive_profile, model_calibration
from plans.silver_city.src.services.route_actor import FORMAT, LEGACY_FORMAT
from plans.silver_city.src.services.route_window import WINDOWS_CM

WIDTH = 64


class Student(nn.Module):
    def __init__(self):
        super().__init__()
        self.embed = nn.Linear(30, WIDTH)
        self.project = nn.Linear(WIDTH, WIDTH)
        self.gru = nn.GRU(WIDTH, WIDTH, batch_first=True)
        self.readout = nn.Linear(WIDTH * 2, WIDTH)
        self.out = nn.Linear(WIDTH, 6)

    def forward(self, x):
        a = F.silu(self.embed(x))
        a = F.silu(self.project(a))
        h, _ = self.gru(a)
        z = F.silu(self.readout(torch.cat((a, h), dim=-1)))
        logits = self.out(z)
        return logits


def load(paths, horizon):
    used = {}
    profile = None
    data, labels, lengths = [], [], []
    for p in paths:
        with np.load(p, allow_pickle=False) as f:
            key = str(int(f["seed"]))
            if key in used or str(f["source"]) != "pc_forward_xyz" or str(f["split"]) != "train":
                raise ValueError("Training sets must have distinct seeds and known schema")
            source_profile = archive_profile(f, examples=True)
            if profile is not None and source_profile != profile:
                raise ValueError("Cannot mix camera calibrations in one training run")
            profile = source_profile
            used[key] = hashlib.sha256(p.read_bytes()).hexdigest()
            ix = list(f["horizons"]).index(horizon)
            xyz = f["xyz"][:, ix]
            y = f["labels"]
            sizes = f["lengths"]
            if (
                xyz.shape != (len(y), 10, 3)
                or y.shape != (len(y), 3)
                or not np.isfinite(xyz).all()
                or not np.isfinite(y).all()
            ):
                raise ValueError("Invalid route samples")
            if (
                int(sizes.sum()) != len(y)
                or (sizes <= 0).any()
                or not np.isin(y[:, 0], [0, 1, 2, 3]).all()
                or (abs(y[:, 1:]) > 1).any()
            ):
                raise ValueError("Incomplete or invalid actions")
            data.append(xyz)
            labels.append(y)
            lengths.extend(sizes.tolist())
    # Fixed unit conversion per point. No player state, labels or clock are used to scale a sample.
    x = np.concatenate(data) / np.array(WINDOWS_CM[horizon], np.float32)[None, :, None]
    x = x - np.array([0.98, 0.0, 0.19], dtype=np.float32)
    return x.reshape((-1, 30)), np.concatenate(labels), np.asarray(lengths, dtype=np.int64), used, profile


def fit(paths, output, horizon, seed, epochs, device, batch):
    if output.exists() or output.with_suffix(".json").exists():
        raise FileExistsError(output)
    torch.manual_seed(seed)
    torch.set_num_threads(4)
    if device == "cuda":
        torch.backends.cudnn.allow_tf32 = True
        torch.set_float32_matmul_precision("high")
    rng = np.random.default_rng(seed)
    x, y, sizes, used, profile = load(paths, horizon)
    print("train", horizon, len(sizes), len(x), seed, device, flush=True)
    x = torch.from_numpy(x).to(device)
    y = torch.from_numpy(y).to(device)
    starts = np.cumsum(sizes) - sizes
    model = Student().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.004, weight_decay=0.0003)
    decay = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, epochs, eta_min=0.0001)
    weights = torch.tensor([1.8, 1.0, 1.0, 1.35], device=device)
    mirror = torch.tensor([1.0, -1.0, 1.0] * 10, device=device)
    t0 = time.perf_counter()
    for epoch in range(epochs):
        order = np.argsort(sizes + rng.uniform(-40.0, 40.0, len(sizes)))
        batches = [order[i : i + batch] for i in range(0, len(order), batch)]
        rng.shuffle(batches)
        sums = torch.zeros(4, device=device)
        for b in batches:
            # Always start at the beginning of the selected route. Loss ignores padding.
            lengths = sizes[b]
            idx = np.arange(lengths.max())[None, :]
            valid = idx < lengths[:, None]
            at = np.where(valid, starts[b, None] + idx, 0)
            ids = torch.as_tensor(at, device=device)
            mask = torch.as_tensor(valid, device=device)
            anchors = x[ids]
            target = y[ids]
            flip = torch.rand((len(b), 1, 1), device=device) > 0.5
            anchors = torch.where(flip, anchors * mirror, anchors)
            turn = torch.where(flip[:, :, 0], -target[:, :, 1], target[:, :, 1])
            pred = model(anchors)
            g = target[:, :, 0].long()
            ce = F.cross_entropy(pred[:, :, :4].transpose(1, 2), g, weight=weights, reduction="none")
            control = torch.tanh(pred[:, :, 4:])
            dy = control[:, :, 0] - turn
            dp = control[:, :, 1] - target[:, :, 2]
            loss = (
                ce
                + dy.square() * (7.0 + 10.0 * (turn.abs() < 0.4))
                + dp.square() * (5.0 + 10.0 * (target[:, :, 2].abs() < 0.4))
            )
            score = (loss * mask).sum() / mask.sum()
            optimizer.zero_grad(set_to_none=True)
            score.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            optimizer.step()
            with torch.no_grad():
                sums += (
                    torch.stack(((pred[:, :, :4].argmax(-1) != g).float(), dy.abs(), dp.abs(), loss))
                    .mul(mask)
                    .sum((1, 2))
                )
        decay.step()
        if epoch in (0, 1, 4) or (epoch + 1) % 5 == 0 or epoch + 1 == epochs:
            errs = (sums / len(x)).cpu().tolist()
            print(
                horizon,
                epoch + 1,
                [round(a, 5) for a in errs],
                round(time.perf_counter() - t0, 1),
                flush=True,
            )
    model.cpu().eval()
    state = {name: value.detach().numpy() for name, value in model.state_dict().items()}
    with output.open("xb") as f:
        np.savez(
            f,
            format=FORMAT if profile == PROFILE else LEGACY_FORMAT,
            **model_calibration(profile),
            horizon=horizon,
            distances_cm=np.array(WINDOWS_CM[horizon]),
            **state,
        )
    result = dict(
        sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
        horizon_m=horizon,
        seed=seed,
        device=device,
        epochs=epochs,
        decisions=len(x),
        trajectories=len(sizes),
        sources=used,
        calibration=model_calibration(profile),
        training_error=errs,
    )
    output.with_suffix(".json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(json.dumps(result), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--examples", type=Path, nargs="+", required=True)
    cli.add_argument("--seed", type=int, required=True)
    cli.add_argument("--horizons", type=int, nargs="+", choices=tuple(WINDOWS_CM), default=[12, 8, 16])
    cli.add_argument("--epochs", type=int, default=38)
    cli.add_argument("--batch", type=int, default=28)
    cli.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    a = cli.parse_args()
    if min(a.epochs, a.batch) < 1:
        cli.error("Expected a positive training budget")
    a.directory.mkdir(parents=True, exist_ok=True)
    for h in a.horizons:
        fit(a.examples, a.directory / f"route{h}.npz", h, a.seed, a.epochs, a.device, a.batch)


if __name__ == "__main__":
    main()
