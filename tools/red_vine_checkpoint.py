"""Prepare offline training inputs or assemble one deployable Red Vine checkpoint."""

import argparse
from hashlib import sha256
import io
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint
from tools.red_vine_native import arena
from tools.train_red_vine_strategy import SIZE


LAYERS = {
    "short-turns": slice(500, 552),
    "readout": slice(552, 590),
    "draw": slice(590, 600),
    "order": slice(4070, 4075),
    "hand-outcome": slice(4080, 4088),
    "shop-outcome": slice(4088, 4096),
}


def trunk(data):
    """The V2 trunk is unchanged during residual/attention training."""
    fields = ("w0", "b0", "w1", "b1", "w2", "b2", "margin", "residual")
    return dict(version=joint.V2_VERSION, **{key: data[key] for key in fields})


def encoded(data):
    stream = io.BytesIO()
    np.savez_compressed(stream, **data)
    return stream.getvalue()


def average(paths, digest):
    weights = []
    for path in paths:
        with np.load(path, allow_pickle=False) as data:
            if data["base"].item() != digest or data["params"].shape != (SIZE,):
                raise ValueError(f"Different training base in {path}")
            weights.append(data["params"])
    params = np.mean(weights, axis=0, dtype=np.float32)
    if not np.isfinite(params).all():
        raise ValueError("Non-finite strategy")
    return params


def prepare(
    source,
    out,
    *,
    base_only=False,
    strategy_only=False,
    unfitted=False,
    strategies=(),
    layers=(),
    offsets=(),
    gain=None,
    search=None,
):
    joint.JointPolicy(source)  # Validate before creating an artifact.
    with np.load(source, allow_pickle=False) as f:
        data = dict(f)
    base = trunk(data)
    digest = sha256(encoded(base)).hexdigest()
    if base_only:
        data = base
    else:
        if strategies:
            params = average(strategies, digest)
        else:
            params = np.zeros(SIZE, np.float32)
            params[: arena.RESIDUAL_SIZE] = data["strategy"]
        if unfitted:
            # Remove only the statistics projections before refitting them.
            params[590:600] = 0
            params[4080:4096] = 0
            data.pop("search", None)
        for name, path in layers:
            if name not in LAYERS:
                raise ValueError(f"Unknown fitted layer {name}")
            with np.load(path, allow_pickle=False) as checkpoint:
                if (
                    sha256(encoded(trunk(checkpoint))).hexdigest() != digest
                    or not np.array_equal(checkpoint["attention"], data["attention"])
                    or checkpoint["gain"].item() != data["gain"].item()
                ):
                    raise ValueError(f"Incompatible shared weights in {path}")
                sl = LAYERS[name]
                params[sl] = checkpoint["strategy"][sl]
                if name in {"draw", "hand-outcome", "shop-outcome"}:
                    data["search"] = arena.search_config(checkpoint["search"])
        for setting in offsets:
            key, value = setting.split("=", 1)
            if not 0 <= int(key) < arena.RESIDUAL_SIZE:
                raise ValueError("Strategy index out of range")
            params[int(key)] += float(value)
        if not np.isfinite(params).all():
            raise ValueError("Non-finite parameter")
        if strategy_only:
            data = dict(base=digest, params=params)
        else:
            if "attention" not in data:
                raise ValueError("Checkpoint has no Transformer")
            data["strategy"] = params[: arena.RESIDUAL_SIZE]
            if gain is not None:
                if not 0 <= gain <= 4:
                    raise ValueError("Invalid residual gain")
                data["gain"] = np.float32(gain)
            if search is not None:
                data.pop("search", None)
                if len(search):
                    data["search"] = arena.search_config(search)
    payload = encoded(data)
    if not strategy_only:
        joint.JointPolicy(io.BytesIO(payload))
    out.parent.mkdir(exist_ok=True, parents=True)
    out.write_bytes(payload)
    return sha256(payload).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=joint.MODEL)
    p.add_argument("--out", type=Path, required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--base-only", action="store_true", help="Recover the frozen V2 training base")
    mode.add_argument("--strategy-only", action="store_true", help="Save a sparse training checkpoint")
    mode.add_argument(
        "--unfitted", action="store_true", help="Remove rollout feature projections for retraining"
    )
    p.add_argument("--strategies", type=Path, nargs="+", default=[])
    p.add_argument(
        "--layer",
        dest="layers",
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "CHECKPOINT"),
        help="Transfer trained rows with identical shared weights: " + ", ".join(LAYERS),
    )
    p.add_argument("--offsets", nargs="+", default=[], help="Add index=value to sparse weights")
    p.add_argument("--gain", type=float)
    p.add_argument(
        "--search",
        nargs="*",
        type=float,
        help="hand_samples shop_samples width hand_gate shop_gate shop_depth. Empty disables sampling.",
    )
    args = p.parse_args()
    if args.out.resolve() == args.source.resolve():
        p.error("Specify a different output path")
    if args.base_only and (
        args.strategies or args.layers or args.offsets or args.gain is not None or args.search is not None
    ):
        p.error("--base-only does not use training or search options")
    print(prepare(**vars(args)))


if __name__ == "__main__":
    main()
