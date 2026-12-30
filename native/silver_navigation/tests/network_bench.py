"""Single-query static planning benchmark. No movement model or trajectory simulation."""

from __future__ import annotations
from argparse import ArgumentParser
import hashlib
import json
import math
from pathlib import Path
import random
import sys
from time import perf_counter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bindings import NativePlanner  # noqa: E402
from routing import resolve  # noqa: E402
from network_audit import z_digest  # noqa: E402


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write(path, report):
    path.write_text(
        json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf8"
    )


def run(release, requests, file, suites, repeat=1, workers=0, phase=0):
    tasks = json.loads(requests.read_bytes())
    source = release / "map"
    dll = release / "silver_navigation.dll"
    if tasks["street_sha"] != sha(source / "streets.bin"):
        raise ValueError("wrong streets")
    rows = [t for t in tasks["cases"] if t["suite"] in suites]
    report = dict(
        requests_sha=sha(requests),
        solver_sha=sha(dll),
        workers=workers,
        phase=phase,
        index_sha=sha(source / "network.bin") if (source / "network.bin").exists() else None,
        request_count=len(rows),
        runs=[],
    )
    before = perf_counter()
    with NativePlanner(dll, source, revision=tasks["revision"], street_policy="cross") as nav:
        report.update(load_ms=1000 * (perf_counter() - before), loaded=nav.street_info)
        warmup = resolve(nav, dict(tasks["warmup"], workers=workers))
        report["warmup_ms"] = warmup["wall_s"] * 1000
        for round_id in range(repeat):
            order = list(rows)
            random.Random(tasks["seed"] + phase + round_id).shuffle(order)
            for j, t in enumerate(order):
                result = resolve(nav, dict(t["args"], workers=workers))
                info = {k: result[k] for k in ["status", "reason", "stats", "street", "wall_s"]}
                info.update(id=t["id"], round=round_id + phase, suite=t["suite"], group=t["group"])
                if result["status"] == "ok":
                    selected = result["selected"]
                    w = selected["walk"]
                    if any(
                        abs(a[2] - h[0]) > 0.0001
                        or abs(b[2] - h[-1]) > 0.0001
                        or any(abs(v - u) > 45.01 for u, v in zip(h, h[1:]))
                        for a, b, h in zip(w["points"], w["points"][1:], w["heights"])
                    ):
                        raise AssertionError(("height profile", t["id"]))
                    if (
                        math.dist(t["args"]["feet_cm"][:2], w["points"][0][:2]) > 1.0
                        or math.dist(t["args"]["goal_cm"][:2], w["points"][-1][:2]) > 1.0
                    ):
                        raise AssertionError(("endpoint", t["id"]))
                    info.update(
                        metrics=selected["metrics"],
                        corridor=selected["corridor"],
                        line=w["points"],
                        z_digest=z_digest(w["heights"]),
                        digest=hashlib.sha256(
                            json.dumps([w["points"], w["heights"], selected["corridor"]]).encode()
                        ).hexdigest(),
                    )
                print(
                    round_id + phase,
                    t["id"],
                    t["group"],
                    result["status"],
                    round(1000 * result["wall_s"], 2),
                    info["street"]["hit"],
                    flush=True,
                )
                report["runs"].append(info)
    write(file, report)


if __name__ == "__main__":
    ap = ArgumentParser(description=__doc__)
    for key in ("release", "requests", "file"):
        ap.add_argument(key, type=Path)
    ap.add_argument("--suites", nargs="+", default=["dev", "field", "gaps", "random"])
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--workers", type=int, default=0)
    ap.add_argument("--phase", type=int, default=0)
    p = ap.parse_args()
    run(p.release, p.requests, p.file, p.suites, p.rounds, p.workers, p.phase)
