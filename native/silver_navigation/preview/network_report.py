"""Build a file:// report with XY, vertex Z, route provenance, and paired timings."""

from __future__ import annotations
import argparse
import base64
from hashlib import file_digest
import gzip
import json
from pathlib import Path
import sys

import numpy as np
from build import ground, StreetData, read, require
from network_data import NetworkData

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))
from network_results import LABELS, MODES, turns  # noqa: E402


def digest(file):
    with file.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def encode(data):
    return base64.b64encode(gzip.compress(data, compresslevel=5, mtime=0)).decode("ascii")


def attach_runs(root, report, g):
    for tag in ["before", "after"]:
        run = read(root / "paired" / f"{tag}-0.json")
        require(
            run["requests_sha"] == report["requests_sha"] and run["solver_sha"] == report[tag]["dll"],
            "Log mismatch",
        )
        index = {r["id"]: r for r in run["runs"]}
        for row in report["rows"]:
            raw = index[row["id"]]
            result = row[tag]
            if raw["status"] != "ok":
                continue
            result["points"] = np.round(raw["line"], 2).tolist()
            result["bends"] = turns(raw["line"], points=True)
            require(len(result["bends"]) == result["tight_runs"], "Inconsistent bend markers")
            spans = []
            if tag == "after" and result["mode"] == 2:
                p = np.asarray(raw["line"])[:, :2]
                dz = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
                first = int(np.argmin(abs(dz - result["lead_m"] * 100)))
                if first > 0:
                    spans.append([0, first, 0])
                for k in raw["street"]["edge_ids"]:
                    a = g.edges[k]
                    last = first + int(a["count"]) - 1
                    kind = int(a["kind"])
                    key = 1 if kind < 4 else 2 if kind < 6 else 3
                    if spans and key == spans[-1][-1]:
                        spans[-1][1] = last
                    else:
                        spans.append([first, last, key])
                    first = last
                if first < len(p) - 1:
                    spans.append([first, len(p) - 1, 0])
            result["spans"] = spans


def package(root, building, output):
    directory = root / "bundle" / "map"
    report = read(root / "results.json")
    graph = StreetData(directory)
    g = NetworkData(directory)
    inp = read(directory / "inputs.json")
    img = read(building.with_suffix(".json"))
    require(
        report["revision"] == inp["revision"] == img["revision"] and digest(building) == img["sha256"],
        "Building mismatch",
    )
    require(
        report["after"]["index"] == digest(directory / "network.bin")
        and report["street_sha"] == digest(directory / "streets.bin")
        and report["layer_sha"] == g.layer,
        "Graph mismatch",
    )
    meta = dict(
        read(directory / "street-summary.json"),
        polys=inp["polys"],
        groundArcs=inp["arcs"],
        detour_sha256=inp["detour_sha256"],
    )
    terrain, motor = ground((directory / "world.bin").read_bytes(), graph, meta)
    report["meta"] = dict(
        box=img["box"], ground=meta["connected"], crossings=meta["lanes"], names=LABELS, modes=MODES
    )
    attach_runs(root, report, g)
    if (root / "validation/results.json").exists():
        held = read(root / "validation/results.json")
        for name in ["before", "after"]:
            require(held[name]["dll"] == report[name]["dll"], "Validation DLL mismatch")
        require(held["after"]["index"] == report["after"]["index"], "Validation graph mismatch")
        attach_runs(root / "validation", held, g)
        report["meta"]["names"] = dict(LABELS, validation="独立抽样 · 单轮")
        for record in held["rows"]:
            if record["suite"] != "random":
                continue
            record["id"] += 1000
            record["suite"] = "validation"
            report["rows"].append(record)
        report["groups"]["validation"] = held["groups"]["random"]
    data = json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    template = (HERE / "network_report.html").read_text("utf-8")
    for token, content in [
        ("CSS", (HERE / "network_report.css").read_text("utf-8")),
        ("JS", (HERE / "network_report.js").read_text("utf-8")),
        ("GROUND", encode(terrain)),
        ("LANE", encode(motor)),
        ("RESULTS", encode(data)),
        ("TOWN", base64.b64encode(building.read_bytes()).decode("ascii")),
    ]:
        template = template.replace("@@" + token + "@@", content)
    output.write_text(template, encoding="utf-8")
    print(output, output.stat().st_size, digest(output))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "building", "output"):
        parser.add_argument(key, type=Path)
    opts = parser.parse_args()
    package(opts.root, opts.building, opts.output)
