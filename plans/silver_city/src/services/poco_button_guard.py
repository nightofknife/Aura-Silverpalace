"""Optional read-only cross-check against the local UE Poco widget geometry."""
from __future__ import annotations

import json
import socket
import struct
from time import monotonic
from uuid import uuid4

import psutil

from ....aura_base.src.platform.contracts import TargetRuntimeError


_ENDPOINT = ("127.0.0.1", 5001)
_MAX_BYTES = 8 * 1024 * 1024


def _read_exact(sock, count, deadline):
    data = bytearray()
    while len(data) < count:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise EOFError
        data.extend(chunk)
    return data


def _read_widgets(target):
    """One visible-only request. No remote host, generic RPC or write methods."""
    target.ensure_alive()
    pid = target.binding.pid
    if not pid:
        raise TargetRuntimeError("poco_target_missing", "Missing bound process ID.")
    try:
        with socket.create_connection(_ENDPOINT, timeout=1.0) as sock:
            # Verify the actual loopback connection before sending any application data.
            local = sock.getsockname()
            if not any(
                c.pid == pid and c.laddr == _ENDPOINT and c.raddr == local and c.status == psutil.CONN_ESTABLISHED
                for c in psutil.net_connections(kind="tcp4")
            ):
                raise TargetRuntimeError("poco_target_mismatch", "The bound client does not own the Poco connection.")
            target.ensure_alive()
            request_id = str(uuid4())
            body = json.dumps({"method": "Dump", "params": [True], "jsonrpc": "2.0", "id": request_id}).encode()
            sock.sendall(struct.pack("<I", len(body)) + body)
            deadline = monotonic() + 1.5
            length, = struct.unpack("<I", _read_exact(sock, 4, deadline))
            if not 0 < length <= _MAX_BYTES:
                raise ValueError
            reply = json.loads(_read_exact(sock, length, deadline))
            if (not isinstance(reply, dict) or reply.get("id") != request_id or reply.get("jsonrpc") != "2.0"
                    or reply.get("error") is not None or not isinstance(reply.get("result"), dict)):
                raise ValueError
            return reply["result"]
    except (EOFError, OSError, ValueError, RecursionError, psutil.Error):
        # Don't include raw responses, account text or remote error messages in logs.
        raise TargetRuntimeError("poco_read_failed", "No valid Poco widget snapshot. No click sent.") from None


def _rectangles(root, screen):
    """Convert normalized center/size to physical screen edges, not desktop-relative percentages."""
    left, top, width, height = screen
    stack = [root]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        data = node.get("payload", {})
        if not isinstance(data, dict) or data.get("visible") is False:
            continue
        children = node.get("children")
        if isinstance(children, list):
            stack.extend(children)
        identifiers = (data.get("type"), data.get("name"), node.get("name"))
        if data.get("clickable") is not True and not any(
            isinstance(name, str) and any(word in name.lower() for word in ("button", "btn", "toggle", "checkbox"))
            for name in identifiers
        ):
            continue
        pos, size = data.get("pos"), data.get("size")
        if not all(isinstance(pair, list) and len(pair) == 2 for pair in (pos, size)):
            continue
        if not all(type(v) in (int, float) and 0 <= v <= 1 for v in pos + size):
            continue
        x, y = pos
        w, h = size
        # A right-side menu container and a full-page login button also cover the gear.
        if min(w, h) == 0 or max(w, h) >= 0.9 or w * h >= 0.5:
            continue
        yield (left + (x - w / 2) * width, top + (y - h / 2) * height,
               left + (x + w / 2) * width, top + (y + h / 2) * height)


def verify_button(target, screen, point, bounds):
    x, y = point
    left, top, width, height = bounds
    expected = left, top, left + width, top + height
    matched = False
    for rect in _rectangles(_read_widgets(target), screen):
        if not (rect[0] <= x < rect[2] and rect[1] <= y < rect[3]):
            continue
        # Slate reports fractional positions, MSAA reports integer physical pixels.
        if any(abs(a - b) > 2 for a, b in zip(expected, rect)):
            raise TargetRuntimeError("poco_button_conflict", "Overlapping button geometry differs. No click sent.")
        matched = True
    if not matched:
        raise TargetRuntimeError("poco_button_missing", "No matching Poco button. No click sent.")
