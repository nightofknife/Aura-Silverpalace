"""Paired timing of two independent DLL bundles. Never calls a controller."""

from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import sys

from network_bench import sha

HERE = Path(__file__).resolve().parent


def paired(before, after, requests, dest, rounds):
    for name in ("streets.bin", "world.bin", "graph.bin"):
        if sha(before / "map" / name) != sha(after / "map" / name):
            raise ValueError("Not a paired comparison: " + name)
    if (before / "map/network.bin").exists() or not (after / "map/network.bin").exists():
        raise ValueError("Expected an R3.1 baseline and a joined release")
    if not 1 <= rounds <= 20:
        raise ValueError("Invalid round count")
    dest.mkdir(parents=True, exist_ok=True)
    for phase in range(rounds):
        pairs = [("before", before), ("after", after)]
        if phase % 4 in (1, 2):
            pairs.reverse()
        for tag, release in pairs:
            path = dest / f"{tag}-{phase}.json"
            if path.exists():
                raise FileExistsError(path)
            print("start", phase, tag, flush=True)
            with path.with_suffix(".log").open("w", encoding="utf8") as f:
                subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(HERE / "network_bench.py"),
                        str(release),
                        str(requests),
                        str(path),
                        "--phase",
                        str(phase),
                    ],
                    check=True,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                )
            data = json.loads(path.read_bytes())
            rows = data["runs"]
            if data["requests_sha"] != sha(requests) or data["request_count"] != len(rows):
                raise ValueError("Inconsistent sample set")
            print(
                "end",
                phase,
                tag,
                len(rows),
                "ok",
                sum(q["status"] == "ok" for q in rows),
                "wall seconds",
                round(sum(q["wall_s"] for q in rows), 3),
                "load ms",
                round(data["load_ms"], 2),
                flush=True,
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ("before", "after", "requests", "dest"):
        ap.add_argument(arg, type=Path)
    ap.add_argument("--rounds", type=int, default=4)
    p = ap.parse_args()
    paired(p.before, p.after, p.requests, p.dest, p.rounds)
