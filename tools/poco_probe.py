"""Talk to the game's Poco TCP endpoint (read-only probes).

Framing used by Poco's Unreal server: a 4-byte big-endian length followed by a
JSON-RPC 2.0 payload.

    python tools/poco_probe.py                 # GetSDKVersion + Dump
    python tools/poco_probe.py --method Dump --save dump.json
    python tools/poco_probe.py --method Click --params '{"x":640,"y":360}'   # ask, do not assume

Nothing here changes game state unless you explicitly send an action method.
"""
from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
from pathlib import Path


def send(sock: socket.socket, payload: dict) -> dict:
    body = json.dumps(payload).encode("utf-8")
    sock.sendall(struct.pack(">I", len(body)) + body)
    header = recv_exact(sock, 4)
    if not header:
        raise RuntimeError("no length prefix in response")
    (length,) = struct.unpack(">I", header)
    raw = recv_exact(sock, length)
    return json.loads(raw.decode("utf-8", "replace"))


def recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        part = sock.recv(size - len(chunks))
        if not part:
            break
        chunks += part
    return bytes(chunks)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5001)
    ap.add_argument("--method", default="")
    ap.add_argument("--params", default="{}")
    ap.add_argument("--save", default="")
    ap.add_argument("--timeout", type=float, default=8.0)
    args = ap.parse_args(argv)

    with socket.create_connection((args.host, args.port), timeout=args.timeout) as sock:
        sock.settimeout(args.timeout)
        for request_id, method in enumerate(
                (args.method,) if args.method else ("GetSDKVersion", "Dump"), start=1):
            params = json.loads(args.params) if args.method else {}
            try:
                reply = send(sock, {"jsonrpc": "2.0", "id": request_id, "method": method,
                                    "params": params})
            except Exception as exc:
                print(f"{method}: failed ({exc})")
                return 1
            text = json.dumps(reply, ensure_ascii=False)
            print(f"{method}: {len(text)} bytes")
            print("  " + text[:400])
            if args.save:
                Path(args.save).write_text(text, encoding="utf-8")
                print(f"  saved to {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
