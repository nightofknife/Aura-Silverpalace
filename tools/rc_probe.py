"""Probe the game's Remote Control HTTP endpoint (localhost only).

Read-only: it sends GETs and reports status codes, then describes one object if
the server answers. Nothing is modified in the game.

    python tools/rc_probe.py
    python tools/rc_probe.py --port 30010 --object /Script/Engine.Default__GameInstance
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import urllib.error
import urllib.request


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.5)
        return sock.connect_ex((host, port)) == 0


def call(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if data:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read(4000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(2000).decode("utf-8", "replace")
    except Exception as exc:  # connection refused, timeout
        return 0, str(exc)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=30010)
    ap.add_argument("--object", default="")
    args = ap.parse_args(argv)

    base = f"http://{args.host}:{args.port}"
    if not port_open(args.host, args.port):
        print(f"{args.host}:{args.port} closed - the server did not start "
              f"(check [/Script/RemoteControlSettings] and the game log)")
        return 1
    print(f"{args.host}:{args.port} open")

    # The RC API answers only under /remote/; a bare GET is a cheap liveness check.
    for method, path in (("GET", "/remote/info"), ("GET", "/remote/version"),
                         ("GET", "/remote/object/describe")):
        status, text = call(base + path, method)
        snippet = " ".join(text.split())[:160]
        print(f"  {method:4} {path:26} -> {status} {snippet}")

    if args.object:
        payload = {"objectPath": args.object, "access": "READ_ACCESS"}
        status, text = call(base + "/remote/object/describe", "PUT", payload)
        print(f"\n  describe {args.object} -> {status}")
        print("  " + " ".join(text.split())[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
