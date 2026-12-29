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
HOST_NAME = "AuraHost.exe"
HOST_SHA256 = "e1722ac43a2ca3309ce8f3bcd4d08f0ceeab4fac535c39abe87a50b1da820171"
LEGACY_HOST_SHA256 = "46b9b3f83f922f5e0181cdc72276bf5230e0c3e861cbd8aba65d4a3d47a53f7e"
PLAN_FILES = ("config.yaml", "tasks/coffee_workshop.yaml", "tasks/red_vine.yaml", "tasks/daily_rewards.yaml",
              "tasks/start_game.yaml", "tasks/close_game.yaml", "tasks/auto_play.yaml",
              "tasks/collect_materials.yaml", "tasks/growth_plan.yaml", "tasks/growth_resources.yaml",
              "src/services/red_vine/red_vine_joint.npz")


def host_source(path=None):
    """Select only the supplied redistributable. Never search for or execute a host."""
    source = Path(path or os.environ.get("AURA_HOST_EXE") or BUILD/"host"/HOST_NAME)
    if source.name.casefold() != HOST_NAME.casefold():
        raise ValueError(f"请指定 {HOST_NAME}，收到的是 {source.name}。")
    if not source.is_file() or not source.stat().st_size:
        raise FileNotFoundError(f"缺少配套宿主 {source}，请用 --host 指定 {HOST_NAME} 的路径。")
    return source


def maps():
    from desktop import markers
    from desktop.route_map import base_map
    sys.path.insert(0, str(PLAN/"reproduction/python"))
    from export_chest_atlas import terrain
    folder = DEST/"地图"
    folder.mkdir(exist_ok=True)
    (folder/"主城路网.json").write_text(atlas.encode(base_map()), encoding="utf8")
    (folder/"地图标注.json").write_text(atlas.encode(markers.layer()), encoding="utf8")
    template = (PLAN/"map-viewer/src/chest-atlas.html").read_text("utf8")
    if (PLAN/"map-viewer/dist/pc/index.html").exists():
        background = terrain()
    else:
        background = ""
        template = template.replace(".25 步行面参考", "坐标网格").replace("PC 1.0.0.25 步行面", "坐标网格")
    template = template.replace("%%TERRAIN%%", background)
    data = json.loads((PLAN/"data/collection-atlas/coordinates.json").read_text("utf8"))
    marker_terrain(folder, data["bounds"])
    for key, name in atlas.NAMES.items():
        rendered = template.replace("%%ATLAS%%", atlas.encode(atlas.static_data(data, key)))
        (folder/(name+".html")).write_text(rendered, encoding="utf8")


def marker_terrain(folder, bounds):
    """Top-down shaded relief. Match the collection atlas' 50 cm projection."""
    import cv2
    import numpy as np

    mesh = DEFAULT_PC_NAVIGATION / "walk-main.detour"
    if not mesh.is_file():
        mesh = mesh.with_suffix(".detour.gz")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        subprocess.run(["node", "scripts/marker-terrain.mjs", str(mesh), tmp], check=True, cwd=PLAN/"map-viewer")
        vertices = np.fromfile(Path(tmp)/"vertices", "<f4").reshape(-1, 3)
        faces = np.fromfile(Path(tmp)/"faces", "<u4").reshape(-1, 3)
    left, bottom, right, top = bounds
    # Detour uses metres with Y up and negative world Y along Z.
    xy = np.rint(vertices[:, (0, 2)]*2 + [-left/50, top/50]).astype(np.int32)
    triangles = xy[faces]
    z = np.clip((vertices[:, 1][faces].mean(axis=1)-285)*1.7+28, 1, 248).astype(np.uint8)
    height = np.zeros(((top-bottom)//50, (right-left)//50), dtype=np.uint8)
    for i in np.argsort(z):
        cv2.fillConvexPoly(height, triangles[i], int(z[i]))
    # Keep labels, roads and route strokes separate so they remain crisp at any zoom.
    contrast = height.astype(np.float32) - cv2.GaussianBlur(height, (0, 0), 3)
    relief = np.clip((height.astype(np.float32)-80)*.24 + contrast*.56, -35, 24)
    bgr = np.clip(np.array([211, 226, 222], np.float32) + relief[:, :, None], 0, 255).astype(np.uint8)
    bgr[height == 0] = (191, 204, 192)
    (folder/"主城地形.png").write_bytes(cv2.imencode(".png", bgr)[1].tobytes())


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
        PLAN / "data/hunt-atlas": ("alert.json", "clusters.json"),
        PLAN / "data/terrain": (revision + ".json.gz",),
        PLAN / "data/collection-atlas": ("coordinates.json", f"materials-{revision}.npz",
                                         f"sand-stances-{revision}.json", f"material-stances-{revision}.json"),
        DEFAULT_PC_NAVIGATION: (
            "navigation-index.json", "walk-main.detour", "navigation-anchors.json", "navigation-vaults.json",
            "navigation-rapid-ascents.json", "navigation-rapid-descents.json", "movement-links.json",
            "navigation-spline-hooks.json", "navigation-fixed-hooks.json", "navigation-fixed-hooks-type2.json",
            "navigation-gaps.json", "hook-map.json"),
    }


def engine():
    if (DEST/"运行库").exists():
        raise FileExistsError("请保留已有构建并选用新的空目录。")
    # PyInstaller only logs a missing hidden import. Fail here before
    # producing a worker that cannot open a bridge session.
    from plans.aura_base.src.platform.windows.wgc_session import PersistentWgcSession
    import comtypes.client
    PersistentWgcSession(hwnd=0).close()
    automation = comtypes.client.GetModule("UIAutomationCore.dll")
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
               "--hidden-import", automation.__name__,
               "--collect-submodules", "packages.aura_core",
               "--exclude-module", "export_chest_atlas", "--exclude-module", "tkinter",
               "--exclude-module", "PySide6", "--exclude-module", "PyQt6"]
        for name in PLAN_FILES:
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


def pack(host=None):
    source = host_source(host)
    verify()
    shutil.copyfile(ROOT/"LICENSE", DEST/"LICENSE.txt")
    (DEST/"使用说明.txt").write_text((ROOT/"desktop/使用说明.txt").read_text("utf8"), encoding="utf-8-sig")
    path = BUILD/(NAME+".zip")
    # Publish only after the combined archive passes the integrity check.
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        archive = Path(tmp)/path.name
        staged = Path(tmp)/HOST_NAME
        shutil.copyfile(source, staged)
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for child in sorted(DEST.rglob("*")):
                if not child.is_file() or child == DEST/HOST_NAME:
                    continue
                parts = child.relative_to(DEST).parts
                if (parts[0] not in {"运行库", "地图", "白银之城助手.exe", "LICENSE.txt", "使用说明.txt",
                                     "THIRD-PARTY-NOTICES.txt"}
                        or child.suffix.lower() in (".log",".jsonl",".pak",".utoc",".ucas")
                        or child.name.casefold() == HOST_NAME.casefold()):
                    raise ValueError(f"Unexpected release content: {child}")
                z.write(child, child.relative_to(BUILD))
            z.write(staged, f"{NAME}/{HOST_NAME}")
        with zipfile.ZipFile(archive) as z:
            for item in ("白银之城助手.exe", HOST_NAME, "运行库/SilverWorker.exe"):
                if not z.getinfo(f"{NAME}/{item}").file_size:
                    raise ValueError(f"程序文件为空：{item}")
            bad = z.testzip()
            if bad is not None:
                raise ValueError(f"压缩包校验失败：{bad}")
        if source.resolve() != (DEST/HOST_NAME).resolve():
            staged.replace(DEST/HOST_NAME)
        archive.replace(path)
    print(path, path.stat().st_size)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=Path, help="配套 AuraHost.exe 文件路径，也可设置 AURA_HOST_EXE")
    parser.add_argument("steps", nargs="*", default=["maps", "engine", "gui", "pack"])
    args = parser.parse_args()
    if "pack" in args.steps:
        try:
            args.host = host_source(args.host)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    DEST.mkdir(parents=True, exist_ok=True)
    for step in args.steps:
        print("Building", step, flush=True)
        if step == "pack":
            pack(args.host)
        else:
            {"maps": maps, "engine": engine, "gui": gui}[step]()
