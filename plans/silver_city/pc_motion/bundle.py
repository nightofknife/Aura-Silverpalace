"""Assemble a local Windows validation kit from numerical tables and allow-listed code."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from ..motion._native import BUILD, HERE, LIBRARY, NATIVE, ROOT
from ..motion.bundle import compact_data
from ..motion.catalog import DEFAULT_DATA, Catalog
from .experiments import generate
from .profile import DEFAULT_PC, PCReference
from .velocity import CURVE_FILE, read_curves

SOURCES = Path(__file__).resolve().parent
RESULTS = ROOT / "dist/silver_city/pc-validation"
PREFIX = "FlatMotion-PC"
REPORTS = (
    "columns.csv",
    "pc-camera.csv",
    "pc-locomotion.csv",
    "pc-schedules.csv",
    "pc-transitions.csv",
    "pc-velocity-clips.csv",
    "pc-checks.json",
    "index.html",
    "pc-curves.html",
    "simulated-baseline.csv",
    "simulated-frame-pacing.csv",
    "sensitivity-only.csv",
)
TARGET = RESULTS.parent / "FlatMotion-PC-check-1.0.0.28-win64.zip"


def compact_reference(ref, folder):
    folder.mkdir(parents=True, exist_ok=True)
    vectors = read_curves(ref)
    aliases = {v: f"v_{i:04d}_" + v.rsplit("_", 1)[-1] for i, v in enumerate(sorted(vectors))}

    def prune(obj):
        if isinstance(obj, dict):
            result = {prune(k): prune(v) for k, v in obj.items()}
            if len(result) != len(obj):
                raise ValueError("non-unique reference identifiers")
            return result
        if isinstance(obj, list):
            return [prune(s) for s in obj]
        if isinstance(obj, str) and obj.startswith("/Game/"):
            return aliases.get(obj, obj.split("/")[-1])
        return obj

    data = prune({k: v for k, v in ref.data.items() if k not in ("sources", "game_settings")})
    packed = gzip.compress(
        json.dumps(prune(vectors), separators=(",", ":"), allow_nan=False).encode(), mtime=0
    )
    data["vector_sha256"] = hashlib.sha256(packed).hexdigest()
    (folder / CURVE_FILE).write_bytes(packed)
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if any(
        key in text for key in ("/Game/", ".uasset", "Users/", "Users\\", ".pak", "keys-by-guid")
    ):
        raise RuntimeError("Unexpected source path in numeric data")
    (folder / DEFAULT_PC.name).write_text(text, encoding="utf8")


def smoke_test(root):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("FLAT_MOTION_", "PYTHONPATH", "PYTHONHOME"))
    }

    def run(*args):
        return subprocess.run(
            [sys.executable, "-B", "-S", *args],
            check=True,
            capture_output=True,
            env=env,
            cwd=root,
            timeout=90,
        )

    run("-c", "from pc_capture import PCRecorder; assert PCRecorder.__name__=='PCRecorder'")
    run("-m", "plans.silver_city.pc_motion", "batch", "captures")
    empty = json.loads((root / "pc-comparisons/status.json").read_text())
    if empty["status"] != "no_paired_pc_data" or empty["files"]:
        raise RuntimeError("Unexpected bundled measurements")
    run("-m", "plans.silver_city.pc_motion", "report", "--out", "self-check")
    for name in REPORTS:
        if (root / "self-check" / name).read_bytes() != (root / name).read_bytes():
            raise RuntimeError("Result changed after unpacking " + name)
    run(
        "-c",
        "from plans.silver_city.motion.trajectory import timeline,save_csv; from plans.silver_city.pc_motion import PCReference; save_csv('captures/simulation.csv',timeline(PCReference().env(),[('W',2,'Run',0,0),('',1,'Run',0,0)]))",
    )
    run("-m", "plans.silver_city.pc_motion", "batch", "captures")
    synthetic = json.loads(
        next((root / "pc-comparisons").glob("simulation-*/report.json")).read_text(encoding="utf8")
    )
    if synthetic["paired_pc_candidate"] or synthetic["open_loop"]["position_cm"]["max"] > 1e-6:
        raise RuntimeError("Unexpected synthetic replay")


def bundle():
    if os.name != "nt" or LIBRARY != "flat_motion.dll":
        raise RuntimeError("Build this package on Windows")
    ref = PCReference()
    generate(RESULTS, ref)
    (RESULTS / "README.md").write_bytes((SOURCES / "README.md").read_bytes())
    with tempfile.TemporaryDirectory(dir=RESULTS.parent) as tmp:
        staging = Path(tmp)
        data = staging / DEFAULT_DATA.relative_to(ROOT)
        config = staging / DEFAULT_PC.parent.relative_to(ROOT)
        compact_data(DEFAULT_DATA, data)
        compact_reference(ref, config)
        packaged = PCReference(config / DEFAULT_PC.name, catalog=Catalog(data))
        if read_curves(packaged).keys() != set(
            f"v_{i:04d}_" + k.rsplit("_", 1)[-1] for i, k in enumerate(sorted(read_curves(ref)))
        ):
            raise RuntimeError("Numeric alias mismatch")
        zip_path = staging / TARGET.name
        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=8
        ) as archive:

            def add(path, name=None):
                archive.write(path, PREFIX + "/" + (name or path.relative_to(ROOT).as_posix()))

            for name in (*REPORTS, "README.md"):
                add(RESULTS / name, name)
            for name in (
                "__init__.py",
                "_native.py",
                "catalog.py",
                "engine.py",
                "dashboard.py",
                "trajectory.py",
                "scenarios.json",
                "viewer/index.html",
                "viewer/style.css",
                "viewer/viewer.js",
            ):
                add(HERE / name)
            for name in (
                "__init__.py",
                "__main__.py",
                "batch.py",
                "capture.py",
                "evaluate.py",
                "experiments.py",
                "profile.py",
                "velocity.py",
                "curves.html",
            ):
                add(SOURCES / name)
            add(SOURCES / "capture.py", "pc_capture.py")
            for path in (
                ROOT / "LICENSE",
                ROOT / "plans/__init__.py",
                ROOT / "plans/silver_city/__init__.py",
                BUILD / LIBRARY,
                BUILD / "flat_motion.wasm",
                NATIVE / "motion.cpp",
                NATIVE / "motion.h",
            ):
                add(path)
            for path in [*data.glob("*.json"), config / DEFAULT_PC.name, config / CURVE_FILE]:
                add(path, path.relative_to(staging).as_posix())
            archive.writestr(
                PREFIX + "/captures/README.txt",
                "Place one independent segment per CSV file here. No sample is included.\n",
            )
        with zipfile.ZipFile(zip_path) as archive:
            if archive.testzip() is not None or len(archive.namelist()) != len(
                set(archive.namelist())
            ):
                raise RuntimeError("Archive validation failed")
            archive.extractall(staging / "verify")
        smoke_test(staging / "verify" / PREFIX)
        zip_path.replace(TARGET)
    digest = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    TARGET.with_suffix(".zip.sha256").write_text(f"{digest}  {TARGET.name}\n", encoding="ascii")
    print("Portable PC validation verified", digest)


if __name__ == "__main__":
    bundle()
