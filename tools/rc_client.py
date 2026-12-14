"""Minimal client for the game's Remote Control HTTP API (localhost).

Read-mostly: describe/property reads are safe. Actions are opt-in per call.

    python tools/rc_client.py --ping
    python tools/rc_client.py --describe /Script/Engine.Default__GameplayStatics
    python tools/rc_client.py --property /Script/Engine.Default__GameInstance ...
    python tools/rc_client.py --call /Script/Engine.Default__GameplayStatics GetGameInstance
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:30010"


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.5)
        return sock.connect_ex((host, port)) == 0


def request(base: str, path: str, method: str = "GET",
            payload: dict | None = None) -> tuple[int, object]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            raw = response.read().decode("utf-8", "replace")
            try:
                return response.status, json.loads(raw)
            except json.JSONDecodeError:
                return response.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw
    except Exception as exc:
        return 0, str(exc)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--ping", action="store_true")
    ap.add_argument("--describe", default="")
    ap.add_argument("--property", default="")
    ap.add_argument("--get", default="")
    ap.add_argument("--set", default="")
    ap.add_argument("--call", nargs=2, metavar=("OBJECT", "FUNCTION"), default=None)
    ap.add_argument("--params", default="{}")
    ap.add_argument("--generate-transaction", action="store_true")
    args = ap.parse_args(argv)

    host = args.base.split("//", 1)[-1].split(":", 1)[0]
    port = int(args.base.rsplit(":", 1)[-1])
    if not port_open(host, port):
        print(f"{args.base} closed")
        return 1
    print(f"{args.base} open")

    if args.ping or not any([args.describe, args.property, args.call]):
        for path in ("/remote/info", "/remote/version"):
            status, body = request(args.base, path)
            print(f"  {path:20} -> {status} {str(body)[:200]}")

    if args.describe:
        payload = {"objectPath": args.describe, "access": "READ_ACCESS"}
        status, body = request(args.base, "/remote/object/describe", "PUT", payload)
        print(f"  describe {args.describe} -> {status}")
        if isinstance(body, dict):
            functions = body.get("Functions") or body.get("functions") or []
            properties = body.get("Properties") or body.get("properties") or []
            print(f"    functions: {len(functions)}  properties: {len(properties)}")
            for fn in functions[:40]:
                name = fn.get("Name") or fn.get("name")
                print(f"      fn {name}")
            for prop in properties[:40]:
                name = prop.get("Name") or prop.get("name")
                print(f"      prop {name}")
        else:
            print("   ", str(body)[:600])

    if args.property and (args.get or args.set):
        payload = {"objectPath": args.property,
                   "propertyName": args.get or args.set,
                   "access": "READ_ACCESS" if args.get else "WRITE_ACCESS"}
        if args.set:
            try:
                payload["propertyValue"] = json.loads(args.set)
            except json.JSONDecodeError:
                payload["propertyValue"] = args.set
        status, body = request(args.base, "/remote/object/property", "PUT", payload)
        print(f"  property {args.property}.{args.get or args.set} -> {status} {str(body)[:300]}")

    if args.call:
        obj, fn = args.call
        payload = {"objectPath": obj, "functionName": fn,
                   "parameters": json.loads(args.params),
                   "generateTransaction": args.generate_transaction}
        status, body = request(args.base, "/remote/object/call", "PUT", payload)
        print(f"  call {obj}.{fn} -> {status} {str(body)[:600]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
