"""Client for the existing local pointer API. Never starts a server."""
from .bridge_io import exchange


def request(pid, operation, args=(), *, timeout_ms=2500):
    """One command per connection. No mode changes, no retries after dispatch."""
    if operation not in ("hit", "click", "drag", "move", "mode") or (operation == "mode" and args):
        raise ValueError("Unknown pointer operation.")
    if not all(type(v) is int or v in ("left", "middle", "right") for v in args):
        raise ValueError("Invalid pointer parameter.")
    line = " ".join([f"POINTER_{operation.upper()}", *map(str, args)]) + "\n"
    data = line.encode("ascii")
    return exchange(pid, data, operation=operation, kind="pointer", timeout_ms=timeout_ms,
                    mutating=operation not in ("hit", "mode"))
