"""Build the full offline V9 layer and the single-file 2D viewer.

Inputs are read-only. Use an empty scratch directory to avoid mixing revisions.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter

HERE = Path(__file__).resolve().parent
NAV = HERE.parent.parent


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ["bundle", "build", "buildings", "work", "out"]:
        ap.add_argument(k, type=Path)
    ap.add_argument("--jobs", type=int, default=5)
    args = ap.parse_args()
    work = args.work
    if args.jobs < 1:
        ap.error("positive worker count required")
    if work.exists() and any(work.iterdir()):
        ap.error("Use a new work directory")
    work.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(exist_ok=True, parents=True)
    tools = args.build / "Release"
    base = [args.bundle, tools, work]
    env = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    timing = {}

    def call(name, *cmd):
        start = perf_counter()
        print(name, flush=True)
        with (work / f"{name}.log").open("wb") as f:
            subprocess.run(list(map(str, cmd)), check=True, env=env, stdout=f, stderr=subprocess.STDOUT)
        timing[name] = round(perf_counter() - start, 3)
        (work / "times.json").write_text(json.dumps(timing, indent=2), encoding="utf-8")

    def bake(name, *extra):
        call(name, sys.executable, "-u", HERE / (name + ".py"), *base, *extra)

    call(
        "compile",
        "cmake",
        "--build",
        args.build,
        "--config",
        "Release",
        "--target",
        "sc_block_grid",
        "sc_block_regions",
        "sc_junction",
        "sc_tests",
        "-j",
        min(args.jobs, 4),
    )
    call("core", "ctest", "--test-dir", args.build, "-C", "Release", "--output-on-failure")
    bake("survey_city", "--jobs", args.jobs)
    call("regions", tools / "sc_block_regions.exe", args.bundle / "map", work)
    # The largest connected component in this revision extends beyond the
    # urban perimeter. The other three large regions use full lattice search.
    bake("city", "--start", 5, "--jobs", args.jobs)
    bake("district")
    bake("fringe", args.buildings)
    bake("recover", "--jobs", args.jobs)
    bake("pockets")
    bake("stitch")
    bake("audit_city", args.out)
    call(
        "preview",
        sys.executable,
        NAV / "preview/build.py",
        args.bundle,
        args.out / "白银之城-全城二级主干道.html",
        "--edition",
        "R3.1",
        "--buildings",
        args.buildings,
        "--city",
        args.out / "secondary.json",
    )
    print(args.out)


if __name__ == "__main__":
    main()
