"""Build the host shared library, plus an optional single-file offline dashboard."""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys

from ._native import BUILD, LIBRARY, NATIVE


def zig():
    if importlib.util.find_spec("ziglang"):
        return [sys.executable, "-m", "ziglang", "c++"]
    if shutil.which("zig"):
        return ["zig", "c++"]
    raise SystemExit("需要 Zig，请执行 python -m pip install ziglang==0.14.1")


def build(browser=False):
    BUILD.mkdir(parents=True, exist_ok=True)
    options = [
        "-std=c++17",
        "-O3",
        "-ffp-contract=off",
        "-fno-exceptions",
        "-fno-rtti",
        "-Wall",
        "-Wextra",
    ]
    if os.name != "nt" and (shutil.which("c++") or os.environ.get("CXX")):
        cmd = [os.environ.get("CXX", "c++"), *options, "-fPIC", "-shared"]
    else:
        cmd = [*zig(), *options, "-nostdlib++", "-shared", "-s"]
    source = str(NATIVE / "motion.cpp")
    subprocess.run([*cmd, source, "-o", str(BUILD / LIBRARY)], check=True, cwd=BUILD)
    print("Built", BUILD / LIBRARY)
    if browser:
        subprocess.run(
            [
                *zig(),
                "-target",
                "wasm32-freestanding",
                *options,
                "-nostdlib",
                "-nostdlib++",
                "-Wl,--no-entry",
                "-Wl,--export-dynamic",
                "-s",
                source,
                "-o",
                str(BUILD / "flat_motion.wasm"),
            ],
            check=True,
            cwd=BUILD,
        )
        print("Built", BUILD / "flat_motion.wasm")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", action="store_true", help="also compile the WebAssembly module")
    build(parser.parse_args().web)
