"""Run from the repository root with python -m desktop.release in an isolated venv."""
import argparse
import gzip
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from xml.etree import ElementTree
import zipfile

from desktop import atlas
from packages.aura_core.runtime.privilege import is_running_as_admin
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION
from tools.red_vine_native.build import compile_source, SOURCE

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT/"plans/silver_city"
APP = ROOT/"desktop/SilverCity"
BUILD = ROOT/"dist/silver_city/desktop"
VERSION = ElementTree.parse(APP/"SilverCity.csproj").findtext("./PropertyGroup/Version")
NAME = f"白银之城助手-{VERSION}-win64"
DEST = BUILD/NAME


def maps():
    sys.path.insert(0, str(PLAN/"reproduction/python"))
    from export_chest_atlas import terrain
    folder = DEST/"地图"
    folder.mkdir(exist_ok=True)
    template = (PLAN/"map-viewer/src/chest-atlas.html").read_text("utf8")
    if (PLAN/"map-viewer/dist/pc/index.html").exists():
        background = terrain()
    else:
        background = ""
        template = template.replace(".25 步行面参考", "坐标网格").replace("PC 1.0.0.25 步行面", "坐标网格")
    template = template.replace("%%TERRAIN%%", background)
    data = json.loads((PLAN/"data/collection-atlas/coordinates.json").read_text("utf8"))
    for key, name in atlas.NAMES.items():
        rendered = template.replace("%%ATLAS%%", atlas.encode(atlas.static_data(data, key)))
        (folder/(name+".html")).write_text(rendered, encoding="utf8")


def copy_navigation_file(source: Path, target: Path):
    """Keep the installed file layout identical for exports and compressed checkouts."""
    if source.name in {"walk-main.detour", "navigation-vaults.json"} and not source.exists():
        with gzip.open(source.with_name(source.name + ".gz"), "rb") as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
    else:
        shutil.copyfile(source, target)


def navigation(runtime):
    """Ship the same offline planner used by DailyRun, isolated from PATH and npm."""
    node = shutil.which("node.exe")
    if not node:
        raise FileNotFoundError("构建历练寻路需要 Node.js x64。")
    version = subprocess.check_output([node, "--version"], text=True).strip()
    license_file = Path(node).with_name("LICENSE")
    if not license_file.is_file():
        license_file = BUILD / f"node-{version}-LICENSE.txt"
        if not license_file.exists():
            with urlopen(f"https://raw.githubusercontent.com/nodejs/node/{version}/LICENSE", timeout=30) as src:
                text = src.read()
            if not text.startswith(b"Node.js is licensed"):
                raise ValueError("未能取得对应版本的 Node.js 许可文件。")
            license_file.write_bytes(text)
    bundle = runtime / "_internal"
    notices = runtime / "licenses"
    notices.mkdir(exist_ok=True)
    (bundle / "navigation").mkdir()
    shutil.copyfile(node, bundle / "navigation/node.exe")
    shutil.copyfile(license_file, notices / f"node-{version}.txt")
    viewer = PLAN / "map-viewer"
    modules = viewer / "node_modules"
    for package in ("fflate", "recast-navigation", "@recast-navigation/core", "@recast-navigation/wasm",
                    "@recast-navigation/generators"):
        shutil.copyfile(modules / package / "LICENSE", notices / (package.replace("/", "-") + ".txt"))
    worker = "scripts/navigation-worker.mjs"
    output = bundle / viewer.relative_to(ROOT) / worker
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(modules / "@esbuild/win32-x64/esbuild.exe"), worker, "--bundle", "--format=esm",
                    "--platform=node", "--target=node22", f"--outfile={output}"], cwd=viewer, check=True)
    for directory, files in navigation_sources().items():
        target = bundle / directory.relative_to(ROOT)
        target.mkdir(parents=True, exist_ok=True)
        for name in files:
            copy_navigation_file(directory / name, target / name)


def navigation_sources():
    data = PLAN / "data/extracted/pc-1.0.0.28"
    # The drop layer is matched to the full navigation revision. Package
    # only the active mesh's layer; never substitute a previous version.
    index = json.loads((DEFAULT_PC_NAVIGATION / "navigation-index.json").read_bytes())
    revision = index["mesh_revision"]
    if len(revision) != 64 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("导航地图修订标识无效。")
    return {
        PLAN / "data/motion": ("route_xyz_v2.npz", "forward_v1.npz", "ground_v2.npz", "actor_v1.npz"),
        data / "motion/parsed": ("characters.json", "camera-assist.json", "curves.json"),
        data / "pc-evidence": ("pc-motion-evidence.json", "pc-velocity-curves.json.gz"),
        PLAN / "data/traffic": ("sp_ow_main.npz",),
        PLAN / "data/terrain": (revision + ".json.gz",),
        DEFAULT_PC_NAVIGATION: (
            "navigation-index.json", "walk-main.detour", "navigation-anchors.json", "navigation-vaults.json",
            "navigation-rapid-ascents.json", "navigation-rapid-descents.json", "movement-links.json",
            "navigation-spline-hooks.json", "navigation-fixed-hooks.json", "navigation-fixed-hooks-type2.json",
            "navigation-gaps.json", "hook-map.json"),
    }


def engine():
    if (DEST/"运行库").exists():
        raise FileExistsError("请保留已有构建并选用新的空目录。")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        work = Path(tmp)
        binary = compile_source(SOURCE/"learn.cpp", work/"sim.dll", shared=True, portable=True)
        motion = compile_source(ROOT/"native/flat_motion/motion.cpp", work/"flat_motion.dll",
                                shared=True, portable=True)
        cmd = [sys.executable, "-m", "PyInstaller", "--onedir", "--console", "--noupx", "--uac-admin",
               "--name", "SilverWorker", "--paths", str(ROOT), "--log-level", "WARN",
               "--distpath", str(work/"bin"), "--workpath", str(work/"build"), "--specpath", tmp,
               "--add-binary", str(binary)+os.pathsep+"tools/red_vine_native",
               "--add-binary", str(motion)+os.pathsep+"native/flat_motion/build",
               "--hidden-import", "windows_capture",
               "--collect-submodules", "packages.aura_core",
               "--exclude-module", "export_chest_atlas", "--exclude-module", "tkinter",
               "--exclude-module", "PySide6", "--exclude-module", "PyQt6"]
        for name in ("config.yaml", "tasks/coffee_workshop.yaml", "tasks/red_vine.yaml", "tasks/daily_rewards.yaml",
                     "src/services/red_vine/red_vine_joint.npz"):
            f = PLAN/name
            cmd += ["--add-data", str(f)+os.pathsep+f.parent.relative_to(ROOT).as_posix()]
        subprocess.run([*cmd, str(ROOT/"desktop/worker.py")], check=True, cwd=ROOT)
        navigation(work/"bin/SilverWorker")
        (work/"bin/SilverWorker").rename(DEST/"运行库")
    notices = DEST/"运行库"/"licenses"
    notices.mkdir(exist_ok=True)
    for dist in metadata.distributions():
        for f in dist.files or ():
            if f.name.lower().startswith(("license", "copying", "notice")) and ".dist-info" in str(f):
                path = notices / dist.metadata["Name"] / f.name
                path.parent.mkdir(exist_ok=True)
                shutil.copyfile(dist.locate_file(f), path)
    shutil.copyfile(Path(sys.base_prefix)/"LICENSE.txt", notices/"Python.txt")


def gui():
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        subprocess.run(["dotnet", "publish", "-c", "Release", "-r", "win-x64", "--self-contained",
                        "true", "-o", tmp], check=True, cwd=APP)
        shutil.copyfile(Path(tmp)/"白银之城助手.exe", DEST/"白银之城助手.exe")
        notices = DEST/"运行库/licenses"
        notices.mkdir(parents=True,exist_ok=True)
        packages = Path(os.environ.get("NUGET_PACKAGES", str(Path.home()/".nuget/packages")))
        deps = next((APP/"bin/Release").glob("*/win-x64/白银之城助手.deps.json"))
        for key in json.loads(deps.read_text("utf-8-sig"))["libraries"]:
            if key.startswith("runtimepack."):
                name,version=key.removeprefix("runtimepack.").split("/")
                for doc in (packages/name.lower()/version).iterdir():
                    if doc.name.lower() in ("license","license.txt","third-party-notices.txt"):
                        shutil.copyfile(doc, notices/(name+"-"+doc.name))
        for f in Path(tmp).glob("*.txt"):
            shutil.copyfile(f, DEST/f.name)


def verify_elevation(executable):
    """Check the actual launch manifest in every language of the final EXE."""
    import pefile
    with pefile.PE(str(executable), fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        manifests = [entry for kind in pe.DIRECTORY_ENTRY_RESOURCE.entries if kind.id == 24
                     for resource in kind.directory.entries if resource.id == 1
                     for entry in resource.directory.entries]
        if not manifests:
            raise ValueError(f"缺少启动清单：{executable}")
        for entry in manifests:
            header = entry.data.struct
            doc = ElementTree.fromstring(pe.get_data(header.OffsetToData, header.Size))
            levels = doc.findall(".//{urn:schemas-microsoft-com:asm.v3}requestedExecutionLevel")
            if len(levels) != 1 or levels[0].get("level") != "requireAdministrator":
                raise ValueError(f"程序未要求管理员权限：{executable}")


def verify():
    worker = DEST/"运行库/SilverWorker.exe"
    verify_elevation(DEST/"白银之城助手.exe")
    verify_elevation(worker)
    if not is_running_as_admin():
        print("已核对两个程序的管理员权限清单。运行时自检需要在管理员终端执行。")
        return
    proc = subprocess.run([str(worker), "--self-check"], cwd=DEST, check=True,
                          stdout=subprocess.PIPE, encoding="utf8", timeout=60)
    print(proc.stdout)
    assert json.loads(proc.stdout)["choices"] > 0


def pack():
    verify()
    shutil.copyfile(ROOT/"LICENSE", DEST/"LICENSE.txt")
    (DEST/"使用说明.txt").write_text((ROOT/"desktop/使用说明.txt").read_text("utf8"), encoding="utf-8-sig")
    path = BUILD/(NAME+".zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for child in sorted(DEST.rglob("*")):
            if child.is_file():
                parts = child.relative_to(DEST).parts
                if parts[0] not in {"运行库", "地图", "白银之城助手.exe", "LICENSE.txt", "使用说明.txt",
                                    "THIRD-PARTY-NOTICES.txt"} or child.suffix in (".log",".jsonl",".pak",".utoc",".ucas"):
                    raise ValueError(f"Unexpected release content: {child}")
                z.write(child, child.relative_to(BUILD))
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
    print(path, path.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("steps", nargs="*", default=["maps", "engine", "gui", "pack"])
    args = parser.parse_args()
    DEST.mkdir(parents=True, exist_ok=True)
    for step in args.steps:
        print("Building", step, flush=True)
        {"maps": maps, "engine": engine, "gui": gui, "pack": pack}[step]()
