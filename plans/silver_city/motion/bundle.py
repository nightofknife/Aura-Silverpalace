"""Build a local portable ZIP. Only explicitly listed code, numeric inputs and results."""

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

from ._native import BUILD, GAITS, HERE, LIBRARY, NATIVE, ROOT
from .catalog import DEFAULT_DATA, Catalog
from .experiments import DEMO_ROLES
from .trajectory import SCENARIOS

RESULTS = ROOT / "dist/silver_city/motion-v0.1"


def compact_data(source, destination):
    """Keep just the fields used by this version. No packages, key bundles or asset paths."""

    def read(name):
        return json.loads((source / (name + ".json")).read_text(encoding="utf-8-sig"))

    source_curves = read("curves")
    profiles = []
    cameras = {}
    curves = {}

    def alias(ref):
        if not ref:
            return ref
        slug = ref.split("/")[-1]
        if slug in curves and curves[slug] != source_curves[ref]:
            raise ValueError("curve name collision")
        curves[slug] = source_curves[ref]
        return slug

    def prune(value):
        if isinstance(value, dict):
            return {k: prune(v) for k, v in value.items()}
        if isinstance(value, str) and value in source_curves:
            return alias(value)
        return value

    names = {}
    for i, (ref, group) in enumerate(read("camera-assist").items()):
        key = f"camera_{i}"
        names[ref] = key
        cameras[key] = [
            prune(g)
            for g in group
            if any(s.split("::")[-1] in ("Locomotion", "Sprint") for s in g["CameraViewStateEnum"])
        ]
    for row in read("characters"):
        if not row["camera_assist"]:
            continue
        modes = {}
        for gait in GAITS:
            src = row["move"]["NormalMoveParamMap"][gait]
            modes[gait] = prune(
                {
                    k: src[k]
                    for k in (
                        "MaxSpeed",
                        "MaxAcceleration",
                        "BrakingDeceleration",
                        "Friction",
                        "RotationYawRate",
                        "bStaticRotRate",
                        "RotYawRateCurve",
                    )
                }
            )
        profiles.append(
            dict(
                id=row["id"],
                internal_name=row["internal_name"],
                camera_assist=[names[s] for s in row["camera_assist"]],
                move={"NormalMoveParamMap": modes},
            )
        )
    data = {"characters": profiles, "curves": curves, "camera-assist": cameras}
    if (source / "capsules.json").exists():
        data["capsules"] = {
            pid: {k: rec[k] for k in ("radius", "half_height")}
            for pid, rec in read("capsules").items()
            if str(pid).isdecimal()
        }
    destination.mkdir(parents=True, exist_ok=True)
    for name, value in data.items():
        text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
        if "/Game/" in text:
            raise ValueError(f"Unexpected asset path in {name}")
        (destination / (name + ".json")).write_text(text, encoding="utf8")
    expected = Catalog(source)
    if Catalog(destination).fingerprint != expected.fingerprint:
        raise RuntimeError("Portable and full PC profiles differ")


def bundle():
    if os.name != "nt" or LIBRARY != "flat_motion.dll":
        raise RuntimeError("The win64 package must be assembled on Windows")
    target = RESULTS.parent / "FlatMotion-v0.1-win64.zip"
    prefix = "FlatMotion/"
    # Build a fresh archive, test it, then replace only our named deliverable.
    with tempfile.TemporaryDirectory(dir=RESULTS.parent) as staging:
        stage = Path(staging)
        compact_data(DEFAULT_DATA, stage / "config")
        out = stage / target.name
        checks = json.loads((RESULTS / "checks.json").read_text())
        if checks["config_sha256"] != Catalog(DEFAULT_DATA).fingerprint:
            raise RuntimeError("Please rerun demo with the current catalog")
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=8) as z:

            def add(path, dest=None):
                z.write(path, prefix + (dest or path.relative_to(ROOT).as_posix()))

            for name in (
                "__init__.py",
                "__main__.py",
                "_native.py",
                "baseline.py",
                "build.py",
                "bundle.py",
                "catalog.py",
                "dashboard.py",
                "engine.py",
                "experiments.py",
                "reach.py",
                "scenarios.json",
                "training.py",
                "trajectory.py",
                "verify_web.py",
                "README.md",
            ):
                add(HERE / name)
            for name in ("index.html", "style.css", "viewer.js"):
                add(HERE / "viewer" / name)
            for name in ("CMakeLists.txt", "motion.h", "motion.cpp"):
                add(NATIVE / name)
            for path in (
                ROOT / "LICENSE",
                ROOT / "plans/__init__.py",
                ROOT / "plans/silver_city/__init__.py",
                ROOT / "tests/test_flat_motion.py",
                BUILD / LIBRARY,
                BUILD / "flat_motion.wasm",
            ):
                add(path)
            for f in (stage / "config").glob("*.json"):
                add(f, (DEFAULT_DATA.relative_to(ROOT) / f.name).as_posix())
            add(RESULTS / "index.html", "index.html")
            add(HERE / "README.md", "README.md")
            for name in (
                "checks.json",
                "summary.csv",
                "baseline.json",
                "benchmark.json",
                "verification.json",
                "numeric-reference.json",
            ):
                add(RESULTS / name, "results/" + name)
            for name in DEMO_ROLES:
                for scenario in SCENARIOS:
                    file = f"{name}-{scenario}.csv"
                    add(RESULTS / "traces" / file, "results/traces/" + file)
        with zipfile.ZipFile(out) as z:
            if z.testzip() is not None or len(z.namelist()) != len(set(z.namelist())):
                raise RuntimeError("Archive verification failed")
        out.replace(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".zip.sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii")
    return target


if __name__ == "__main__":
    print(bundle())
