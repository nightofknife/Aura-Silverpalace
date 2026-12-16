"""Build static PC reports or evaluate an independently recorded PC trace."""

import argparse
import json
from pathlib import Path

from ..motion._native import ROOT
from .batch import batch
from .evaluate import evaluate
from .experiments import generate
from .profile import DEFAULT_PC, PCReference


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reference", type=Path, default=DEFAULT_PC)
    commands = p.add_subparsers(dest="cmd", required=True)
    report = commands.add_parser("report")
    report.add_argument("--out", type=Path, default=ROOT / "dist/silver_city/pc-validation")
    compare = commands.add_parser("compare")
    compare.add_argument("trace", type=Path)
    compare.add_argument("--out", type=Path)
    multi = commands.add_parser("batch")
    multi.add_argument("folder", type=Path)
    multi.add_argument("--out", type=Path)
    args = p.parse_args()
    ref = PCReference(args.reference)
    if args.cmd == "report":
        d = generate(args.out, ref)
        print(d["validation"], args.out.resolve())
    elif args.cmd == "batch":
        result = batch(
            args.folder, args.out or args.folder.parent / "pc-comparisons", reference=ref
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        result = evaluate(
            args.trace, args.out or args.trace.with_suffix(".comparison"), reference=ref
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
