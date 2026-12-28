"""Check the exact Windows release archive before handing it to Actions."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

from desktop import release


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_data(archive):
    files = [directory / name for directory, names in release.navigation_sources().items()
             for name in names]
    files.extend(release.PLAN / name for name in (
        "config.yaml", "tasks/coffee_workshop.yaml", "tasks/red_vine.yaml",
        "tasks/daily_rewards.yaml", "tasks/collect_materials.yaml",
        "src/services/red_vine/red_vine_joint.npz"))
    for path in files:
        entry = f"{release.NAME}/运行库/_internal/{path.relative_to(release.ROOT).as_posix()}"
        with (path.open("rb") if path.is_file() else gzip.open(str(path) + ".gz")) as src, \
                archive.open(entry) as packed:
            if digest(src) != digest(packed):
                raise ValueError(f"Runtime data mismatch: {entry}")
    print(f"Verified {len(files)} runtime data files")


def verify_navigation():
    runtime = release.DEST / "运行库/_internal"
    script = runtime / "plans/silver_city/map-viewer/scripts/navigation-worker.mjs"
    nav = runtime / release.DEFAULT_PC_NAVIGATION.relative_to(release.ROOT)
    probe = subprocess.run([str(runtime / "navigation/node.exe"), str(script), str(nav)],
                           input="", stdout=subprocess.PIPE, check=True, timeout=180, encoding="utf8")
    info = json.loads(probe.stdout.splitlines()[0])
    expected = json.loads((nav / "navigation-index.json").read_bytes())["mesh_revision"]
    if (info["mesh_revision"] != expected or not info["terrain"]["available"]
            or not info["road_network"]["available"] or not info["road_network"]["lanes"]
            or not info["directed_vault_candidates"]):
        raise ValueError("Incomplete navigation data")
    print(f"Verified mesh {expected}, {info['road_network']['lanes']} lanes and terrain")


def main():
    source = release.BUILD / (release.NAME + ".zip")
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        expected = {release.NAME + "/" + item for item in (
            "白银之城助手.exe", "AuraHost.exe", "运行库/SilverWorker.exe", "运行库/_internal/navigation/node.exe")}
        if (len(set(name.casefold() for name in names)) != len(names)
                or {name for name in names if name.lower().endswith(".exe")} != expected):
            raise ValueError("Unexpected executables or duplicate ZIP entries")
        if archive.getinfo(release.NAME + "/AuraHost.exe").file_size != release.host_source().stat().st_size:
            raise ValueError("Incorrect host size")
        verify_data(archive)
    verify_navigation()
    tag = "V" + release.VERSION.removesuffix(".0")
    output = release.BUILD / f"Aura-Silverpalace-{tag}-win64.zip"
    shutil.copyfile(source, output)
    with output.open("rb") as stream:
        print(f"{output.name} SHA256 {digest(stream)}")
    if "GITHUB_OUTPUT" in os.environ:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf8") as out:
            print(f"bundle={output.as_posix()}", file=out)


if __name__ == "__main__":
    main()
