"""Build offline simulation code only. No client, hooks or installation required."""
import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parents[1]


def compile_source(src: Path, out: Path, shared=False, *, portable=False):
    src, out = Path(src).resolve(), Path(out).resolve()
    out.parent.mkdir(exist_ok=True, parents=True)
    env = os.environ.copy()
    if os.name == 'nt':
        vs = Path(env.get("ProgramFiles", "C:/Program Files")) / 'Microsoft Visual Studio/2022'
        compilers = sorted(vs.glob("*/VC/Tools/MSVC/*/bin/Hostx64/x64/cl.exe"))
        sdks = [Path("D:/Windows Kits/10"), Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Windows Kits/10"]
        headers = sorted(p for sdk in sdks for p in sdk.glob("Include/10.*/ucrt/crtdbg.h"))
        if compilers and headers:
            cl, inc = compilers[-1], headers[-1].parents[1]
            vc = cl.parents[3]
            lib = inc.parents[1] / "Lib" / inc.name
            env["PATH"] = str(cl.parent) + os.pathsep + env["PATH"]
            env["INCLUDE"] = os.pathsep.join(map(str, (vc/"include", inc/"ucrt", inc/"um", inc/"shared")))
            env["LIB"] = os.pathsep.join(map(str, (vc/"lib/x64", lib/"ucrt/x64", lib/"um/x64")))
        elif shutil.which("cl"):
            cl = "cl"
        else:
            cl = None
        if cl:
            cmd = [str(cl), "/nologo", "/O2", "/EHsc", "/std:c++17", "/utf-8", "/MT",
                   *([] if portable else ["/arch:AVX2"]), "/fp:precise", "/DNOMINMAX", "/I"+str(SOURCE),
                   str(src), "/Fe"+str(out)] + (["/LD"] if shared else [])
        else:
            # The ziglang wheel includes the Windows GNU target and C++ runtime.
            spec = find_spec("ziglang")
            if not spec or not spec.origin:
                raise FileNotFoundError("Install Visual C++ x64 with Windows SDK or pip install ziglang==0.14.1")
            zig = Path(spec.origin).with_name("zig.exe")
            cmd = [str(zig), "c++", "-target", "x86_64-windows-gnu", "-std=c++17",
                   "-O2", *([] if portable else ["-mavx2", "-mfma"]), "-ffp-contract=off", "-DNOMINMAX",
                   "-I", str(SOURCE), str(src), "-o", str(out)] + (["-shared"] if shared else [])
    else:
        cmd = [env.get("CXX", "c++"), "-std=c++17", "-O3", "-march=native", "-pthread",
               "-I", str(SOURCE), str(src), "-o", str(out)] + (["-shared", "-fPIC"] if shared else [])
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        result = subprocess.run(cmd, cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode:
            raise RuntimeError(result.stdout.decode(errors='replace'))
    return out


def library():
    if getattr(sys, "frozen", False):
        dll = SOURCE / "sim.dll"
        if not dll.is_file():
            raise FileNotFoundError("红藤推理库缺失，请重新完整解压助手。")
        return dll
    h = hashlib.sha256()
    for part in [Path(__file__), SOURCE/'learn.cpp', *sorted(SOURCE.glob('*.hpp'))]:
        h.update(part.read_bytes())
    folder = ROOT / "logs/redvine/native" / h.hexdigest()[:16]
    out = folder / ("sim.dll" if os.name == "nt" else "sim.so")
    if not out.exists():
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            built = compile_source(SOURCE/'learn.cpp', Path(tmp)/out.name, shared=True)
            try:
                built.replace(out)
            except PermissionError:
                if not out.exists():
                    raise
    return out


if __name__ == "__main__":
    print(library())
