"""Audit the local PC reconstruction. Never infer ground from a partition box."""
from __future__ import annotations

import collections
import csv
import hashlib
import json
import mmap
import os
import re
import sqlite3
import struct
from pathlib import Path

from scan_navigation_objects import ROOT, class_path, load_exports, script_classes, win_path

NAV = Path(os.environ["GRAYBOX_NAV_SOURCE"]).resolve()
TERRAIN = ("landscape", "heightfield", "recastnav", "navigationdatachunk")


def scan_terrain():
    classes = script_classes()
    hits = collections.defaultdict(collections.Counter)
    errors = []
    packages = {}
    versions = set()
    with (ROOT / "asset-index.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            match = re.search(r"-(\d+\.\d+\.\d+\.\d+)-", row["archive"])
            if match:
                versions.add(tuple(map(int, match[1].split("."))))
            name = row["asset"]
            if row["state"] != "verified" or row["role"] != "map" or not name.lower().endswith(".umap"):
                continue
            packages[Path(name).stem.lower()] = name
            try:
                with open(win_path(ROOT / name), "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    _, exports = load_exports(data)
                for item in exports:
                    kind = class_path(item["class_index"], exports, classes).split(".")[-1]
                    if any(term in kind.lower() for term in TERRAIN):
                        hits[kind][name] += 1
            except (OSError, ValueError, struct.error, UnicodeError) as exc:
                errors.append([name, str(exc)])
    if not versions or max(versions) not in {(1, 0, 0, 25), (1, 0, 0, 28)}:
        raise ValueError("Expected a supported PC asset inventory, including removal markers")
    return packages, hits, errors, ".".join(map(str, max(versions)))


def summary():
    def read(path):
        return path.read_text(encoding="utf-8-sig")

    packages, hits, errors, version = scan_terrain()
    build = json.loads(read(NAV / "walk-main-build.json"))
    extraction = json.loads(read(ROOT / "extraction-report.json"))
    paks = json.loads(read(ROOT / "pak-navigation-report.json"))
    collision = json.loads(read(NAV / "collision-coverage.json"))
    unresolved = json.loads(read(NAV / "fastgeo-main/unresolved-shapes.json"))
    devices = json.loads(read(NAV / "movement-links.json"))
    anchors = json.loads(read(NAV / "movement-walk-anchors.json"))
    known = {n["id"] for n in anchors["nodes"]}
    extra = [e for e in devices["geometric_links"] if e["from"] in known and e["to"] in known]
    anchors["links"].extend(extra)
    anchors["source_nodes"] = {n["id"]: n for n in devices["nodes"] if n["id"] in known}
    (NAV / "navigation-anchors.json").write_text(json.dumps(anchors, sort_keys=True), encoding="utf-8")
    by_grid = collections.defaultdict(collections.Counter)
    unknown = []
    with sqlite3.connect((NAV / "collision-and-walk.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
        regular = {Path(row[0]).stem.lower() for row in db.execute("SELECT DISTINCT asset FROM placement")}
        fast = json.loads(read(NAV / "fastgeo-main/model.json"))
        used_cells = {row[2] for row in fast["parts"]}
        placed = regular | {Path(fast["sources"][idx]).stem.lower() for idx in used_cells}
        for name, grid, *bounds in db.execute("SELECT * FROM world_partition"):
            stem = Path(name).stem.lower()
            state = "missing_package" if stem not in packages else (
                "has_placement" if stem in placed else "no_decoded_placement")
            by_grid[str(grid)][state] += 1
            if state != "has_placement":
                unknown.append([name, grid, state, *bounds])
    gaps = {"unplaced_cells": unknown, "bounds_order": "xmin xmax ymin ymax zmin zmax cm",
            "terrain_exports": hits, "scan_errors": errors}
    digest = hashlib.sha256(version.encode())
    for file in ("walk-main.detour", "navigation-anchors.json"):
        digest.update((NAV / file).read_bytes())
    gaps["mesh_revision"] = digest.hexdigest()
    (NAV / "navigation-gaps.json").write_text(json.dumps(gaps, ensure_ascii=False), encoding="utf-8")
    return {
        "map_id": "SP_OW_Main", "map_version": version, "mesh_revision": digest.hexdigest(),
        "coverage_complete": False, "evidence": "reconstructed_collision",
        "default_route_style": "stable" if build.get("solid_fill") else "short",
        "stable_path_revision": 2 if build["geometry"].get("destructibles") else 1,
        "map_packages": len(packages), "scan_errors": len(errors), "partition_cells": by_grid,
        "terrain_exports": {k: sum(v.values()) for k, v in hits.items()},
        "unavailable_files": len(extraction["unavailable_files"]),
        "unreadable_indexes": len(extraction["unreadable_indexes"]),
        "missing_pak_inputs": len(paks["missing"]), "unreadable_paks": len(paks["unreadable_paks"]),
        "missing_mesh_packages": len(unresolved["external_packages"]),
        "unresolved_collision_payloads": len(unresolved["collision_payloads"]),
        "component_parse_issues": sum(e["count"] for e in collision["parse_errors"]),
        "regular_missing_mesh_references": collision["counts"].get("mesh_asset_not_present", 0),
        "regular_without_decoded_shapes": collision["counts"].get("mesh_has_no_decoded_triangles", 0),
        "destructibles": build["geometry"].get("destructibles"),
        "fastgeo_components": fast["decodedComponents"],
        "fastgeo_counts": fast["counts"],
        "tile_audit": build.get("tile_audit"),
        "collision_triangles": build["geometry"]["triangles"], "walk_triangles": build["navmesh_triangles"],
        "agent": build["agent_assumptions"], "configured_links": len(devices["links"]),
        "anchored_links": build["movement_links_with_both_anchors"],
        "geometric_links": len(devices["geometric_links"]), "anchored_geometric_links": len(extra),
        "other_candidates": len(devices["unverified_candidates"]), "live_verified_links": 0,
    }


if __name__ == "__main__":
    report = summary()
    (NAV / "navigation-index.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))
