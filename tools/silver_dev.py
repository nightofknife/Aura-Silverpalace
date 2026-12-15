#!/usr/bin/env python3
"""Development control client for the resident auratab host.

Examples:
  python tools/silver_dev.py status
  python tools/silver_dev.py reload native/tab_hook/build/auratab_payload_alt.dll
  python tools/silver_dev.py build-reload --tag dev
  python tools/silver_dev.py request KEY_CLICK LK_Key_Mouse0 60 1500
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.tab_hook_backend import (  # noqa: E402
    BridgeUnavailable,
    _PipeClient,
    find_game_pid,
)


def print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def resolve_pid(pid: int | None) -> int | None:
    return pid if pid is not None else find_game_pid()


def request(pid: int | None, line: str) -> int:
    target = resolve_pid(pid)
    if target is None:
        print("no unique SilverPalaceClient-Win64-Shipping.exe process", file=sys.stderr)
        return 2
    try:
        response = _PipeClient.request(target, line)
    except BridgeUnavailable as exc:
        print(f"bridge unavailable: {exc.code}: {exc.detail}", file=sys.stderr)
        return 2
    print_json(response)
    return 0 if response.get("ok", response.get("bridge")) else 1


def build_payload(out_path: Path, tag: str) -> int:
    build_script = ROOT / "native" / "tab_hook" / "build.ps1"
    powershell = "powershell.exe"
    command = [
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(build_script),
        "-PayloadOut", str(out_path),
        "-PayloadTag", tag,
    ]
    print("building payload:", out_path, flush=True)
    result = subprocess.run(command)
    if result.returncode != 0:
        print(f"payload build failed: exit {result.returncode}", file=sys.stderr)
    return result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="White Silver City auratab host development client")
    parser.add_argument("--pid", type=int, default=None, help="explicit game PID")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="query host/payload status")

    reload_parser = sub.add_parser("reload", help="load a payload file into the running host")
    reload_parser.add_argument("path", type=Path)
    reload_parser.add_argument("--loader", choices=("auto", "manual", "loadlibrary"), default=None)

    build_parser = sub.add_parser(
        "build-reload", help="build a timestamped payload, then reload it into the running host"
    )
    build_parser.add_argument("--tag", default="dev")
    build_parser.add_argument("--loader", choices=("auto", "manual", "loadlibrary"), default=None)

    request_parser = sub.add_parser(
        "request", help="send one raw resident bridge command"
    )
    request_parser.add_argument("words", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    if args.command == "status":
        return request(args.pid, "STATUS")
    if args.command == "request":
        line = " ".join(args.words).strip()
        if not line:
            print("request expects a bridge command", file=sys.stderr)
            return 2
        return request(args.pid, line)
    if args.command == "reload":
        target = args.path.expanduser().resolve()
        line = "RELOAD"
        if args.loader:
            line += " " + args.loader
        line += " " + str(target)
        return request(args.pid, line)
    if args.command == "build-reload":
        if not re.fullmatch(r"[A-Za-z0-9_]+", args.tag):
            print("tag must contain only letters, digits and underscores", file=sys.stderr)
            return 2
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        build_tag = f"{args.tag}_{stamp}"
        out_dir = ROOT / "native" / "tab_hook" / "build" / "payloads"
        out_path = out_dir / f"auratab_payload_{build_tag}.dll"
        built = build_payload(out_path, build_tag)
        if built != 0:
            return built
        target = resolve_pid(args.pid)
        if target is None:
            print_json({"built": str(out_path), "reloaded": False, "reason": "target_not_running"})
            return 1
        line = "RELOAD"
        if args.loader:
            line += " " + args.loader
        line += " " + str(out_path)
        try:
            response = _PipeClient.request(target, line)
        except BridgeUnavailable as exc:
            print_json({
                "built": str(out_path), "reloaded": False,
                "reason": exc.code, "detail": exc.detail,
            })
            return 1
        print_json({"built": str(out_path), "reload": response})
        return 0 if response.get("ok") else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
