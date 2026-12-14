"""Development probe for the locally injected aura_tab_bridge.

The bridge must already be in the game process. This helper never injects a
DLL; it only sends an `E <timeout_ms> <lua>` request to the existing local
named pipe. The Lua source is flattened to one line before transmission.
"""
from __future__ import annotations

import argparse
import json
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


def _flatten_lua(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, default=None)
    parser.add_argument("--timeout-ms", type=int, default=3000)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--lua", default=None)
    source.add_argument("--lua-file", type=Path, default=None)
    parser.add_argument("--raw", action="store_true",
                        help="print the Lua result string without the outer JSON")
    args = parser.parse_args(argv)

    if args.lua is not None:
        lua = args.lua
    elif args.lua_file is not None:
        lua = args.lua_file.read_text(encoding="utf-8")
    else:
        lua = sys.stdin.read()
    lua = _flatten_lua(lua)
    if not lua:
        parser.error("empty Lua source")
    if not 100 <= args.timeout_ms <= 30000:
        parser.error("--timeout-ms must be between 100 and 30000")

    pid = args.pid if args.pid is not None else find_game_pid()
    if pid is None:
        print("no unique SilverPalaceClient-Win64-Shipping.exe process", file=sys.stderr)
        return 2

    try:
        payload = _PipeClient.request(pid, f"E {args.timeout_ms} {lua}")
    except BridgeUnavailable as exc:
        print(f"bridge unavailable: {exc.code}: {exc.detail}", file=sys.stderr)
        return 2

    if args.raw:
        if payload.get("ok") and isinstance(payload.get("result"), str):
            print(payload["result"])
            return 0
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1

    result = payload.get("result")
    if isinstance(result, str):
        try:
            payload["result_json"] = json.loads(result)
        except json.JSONDecodeError:
            pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
