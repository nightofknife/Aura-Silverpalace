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
    files.extend(release.PLAN / name for name in release.PLAN_FILES)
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
    # Validate actual route geometry as well as the worker's capability list.
    request = dict(op="plan", feet_cm=[136702.06, 32734.9, 32117.51],
                   goal_cm=[136625., 30150., 32147.24], grounded=True, capabilities=[], route_style="stable")
    probe = subprocess.run([str(runtime / "navigation/node.exe"), str(script), str(nav)],
                           input=json.dumps(request)+"\n", stdout=subprocess.PIPE, check=True, timeout=180,
                           encoding="utf8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    hello, planned = probe.stdout.splitlines()[:2]
    info = json.loads(hello)
    expected = json.loads((nav / "navigation-index.json").read_bytes())["mesh_revision"]
    if (info["mesh_revision"] != expected or not info["terrain"]["available"]
            or not info["road_network"]["available"] or not info["road_network"]["lanes"]
            or not info["directed_vault_candidates"]):
        raise ValueError("Incomplete navigation data")
    from desktop.route_map import RouteStream
    route = json.loads(planned)
    stream = RouteStream(lambda *args, **kwargs: None)
    stream(dict(stage="plan", route=route))
    if not stream.path or stream.player is None or route.get("mesh_revision") != expected:
        raise ValueError("Missing route or display geometry")
    print(f"Verified route with {sum(map(len, stream.path))} waypoints")
    print(f"Verified mesh {expected}, {info['road_network']['lanes']} lanes and terrain")


def verify_archive(source):
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        expected = {release.NAME + "/" + item for item in (
            "白银之城助手.exe", "AuraHost.exe", "运行库/SilverWorker.exe", "运行库/_internal/navigation/node.exe")}
        if (len(set(name.casefold() for name in names)) != len(names)
                or {name for name in names if name.lower().endswith(".exe")} != expected):
            raise ValueError("Unexpected executables or duplicate ZIP entries")
        if archive.getinfo(release.NAME + "/AuraHost.exe").file_size != release.host_source().stat().st_size:
            raise ValueError("Incorrect host size")
        with archive.open(release.NAME + "/AuraHost.exe") as packed, release.host_source().open("rb") as source_host:
            expected = digest(source_host)
            if expected not in (release.HOST_SHA256, release.LEGACY_HOST_SHA256) or digest(packed) != expected:
                raise ValueError("Bundled host does not match the desktop host version")
        from desktop.route_map import base_map
        if json.loads(archive.read(release.NAME + "/地图/主城路网.json")) != base_map():
            raise ValueError("Bundled road layer is stale")
        from desktop import markers
        if json.loads(archive.read(release.NAME + "/地图/地图标注.json")) != markers.layer():
            raise ValueError("Bundled marker layer is stale")
        with archive.open(release.NAME + "/地图/主城地形.png") as terrain:
            from PIL import Image
            with Image.open(terrain) as raster:
                if raster.format != "PNG" or raster.size != (3680, 2880):
                    raise ValueError("Incorrect marker terrain dimensions")
                raster.verify()
        verify_data(archive)


def main():
    source = release.BUILD / (release.NAME + ".zip")
    verify_archive(source)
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
