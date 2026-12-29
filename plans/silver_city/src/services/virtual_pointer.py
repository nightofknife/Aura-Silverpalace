"""Client-pixel gestures on one bound Silver Palace window."""
from dataclasses import dataclass
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import pointer_transport


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


@dataclass(frozen=True)
class PointerGesture:
    operation: str
    x: int
    y: int
    end_x: int | None = None
    end_y: int | None = None
    button: str = "left"
    hold_ms: int = 60
    duration_ms: int = 300

    def __post_init__(self):
        if self.operation not in ("hit", "move", "click", "drag"):
            raise TargetRuntimeError("pointer_invalid", "Expected hit, move, click or drag.")
        if self.button not in ("left", "right", "middle"):
            raise TargetRuntimeError("pointer_invalid", "Expected left, right or middle.")
        if not _integer(self.hold_ms, 0, 10000) or not _integer(self.duration_ms, 16, 10000):
            raise TargetRuntimeError("pointer_invalid", "Invalid click hold or drag duration in milliseconds.")
        if self.operation == "drag":
            if self.end_x is None or self.end_y is None or (self.x, self.y) == (self.end_x, self.end_y):
                raise TargetRuntimeError("pointer_invalid", "Drag requires a distinct end point.")
        elif self.end_x is not None or self.end_y is not None:
            raise TargetRuntimeError("pointer_invalid", "Only drag accepts an end point.")
        for x, y in self.points:
            if not _integer(x, 0, 2**31 - 1) or not _integer(y, 0, 2**31 - 1):
                raise TargetRuntimeError("bridge_point_invalid", "Expected non-negative integer coordinates.")

    @property
    def points(self):
        if self.operation == "drag":
            return ((self.x, self.y), (self.end_x, self.end_y))
        return ((self.x, self.y),)

    def send(self, pid):
        args = (self.x, self.y)
        delay = 0
        if self.operation == "click":
            delay = self.hold_ms
            args += (self.button, delay)
        elif self.operation == "drag":
            delay = self.duration_ms
            args += (self.end_x, self.end_y, self.button, delay)
        return pointer_transport.request(pid, self.operation, args, timeout_ms=4000 + delay)


def _viewport(target, background_only):
    target.ensure_valid()
    if target.is_minimized():
        raise TargetRuntimeError("window_not_visible", "Virtual input cannot restore a minimized window.")
    if background_only and target.is_foreground():
        raise TargetRuntimeError("bridge_foreground_conflict", "The game is no longer in the background.")
    client = target.get_client_rect()
    screen = target.get_client_rect_screen()
    if client[2:] != screen[2:]:
        raise TargetRuntimeError("pointer_scale_mismatch", "Capture and physical client pixels differ.")
    return target.binding.pid, target.hwnd, client, screen


def probe_service(target):
    """Check availability without changing mode, hovering or sending a gesture."""
    try:
        pid, _, _, _ = _viewport(target, background_only=False)
        reply = pointer_transport.request(pid, "mode", timeout_ms=500)
        if (reply.get("ok") is not True or reply.get("command") != "pointer_mode"
                or type(reply.get("active")) is not bool):
            return {"ok": False, "code": "pointer_incompatible"}
        return {"ok": True, "backend": "virtual_pointer", "virtual_mode": reply["active"]}
    except TargetRuntimeError as exc:
        return {"ok": False, **exc.to_dict()}


def _check_reply(reply, gesture, screen):
    op = gesture.operation
    if reply.get("ok") is not True or reply.get("command") != f"pointer_{op}":
        reason = str(reply.get("reason") or reply.get("error") or "invalid_reply")[:128]
        if reason.lower().startswith("usage:") or reason in ("unknown_command", "unknown_pointer_command"):
            raise TargetRuntimeError("pointer_incompatible", "The connected service does not expose virtual input.",
                                     {"operation": op})
        raise TargetRuntimeError("pointer_rejected", f"Pointer service rejected {op} ({reason}).",
                                 {"operation": op, "reason": reason, "reply": reply})
    expected = {}
    if op == "drag":
        expected.update(client_x1=gesture.x, client_y1=gesture.y, client_x2=gesture.end_x, client_y2=gesture.end_y,
                        duration_ms=gesture.duration_ms)
        if "release_x" in reply or "release_y" in reply:
            expected.update(release_x=gesture.end_x, release_y=gesture.end_y)
    else:
        expected.update(client_x=gesture.x, client_y=gesture.y,
                        screen_x=screen[0] + gesture.x, screen_y=screen[1] + gesture.y)
    if op == "click":
        expected["hold_ms"] = gesture.hold_ms
    if op in ("click", "drag"):
        expected["button"] = gesture.button
    if any(type(reply.get(k)) is not type(v) or reply[k] != v for k, v in expected.items()):
        raise TargetRuntimeError("pointer_reply_mismatch", "Pointer receipt does not match the requested gesture.")
    if op == "move":
        if type(reply.get("virtual_mode")) is not bool:
            raise TargetRuntimeError("pointer_reply_mismatch", "Missing virtual position mode.")
        return
    if not _integer(reply.get("path_count"), 0, 2**31 - 1):
        raise TargetRuntimeError("pointer_reply_mismatch", "Invalid hit path.")
    if op == "hit":
        return
    if not reply["path_count"] or reply.get("down_handled") is not True or reply.get("up_handled") is not True:
        raise TargetRuntimeError("pointer_unhandled", "Press and release were not both confirmed.")
    if op == "drag" and (not _integer(reply.get("steps"), 1, 10000)
                         or not _integer(reply.get("move_handled_count"), 1, reply["steps"])):
        raise TargetRuntimeError("pointer_unhandled", "No drag movement was confirmed.")


def _post_frame(capture, previous_id, acknowledged):
    # The latest texture may still precede the reply, even if its ID changed.
    deadline = acknowledged + 1.0
    while True:
        frame = capture()
        if (frame.frame_id and frame.frame_id != previous_id and frame.captured_at_monotonic is not None
                and frame.captured_at_monotonic >= acknowledged):
            return frame
        if monotonic() >= deadline:
            raise TargetRuntimeError("bridge_frame_stalled", "No new frame after pointer acknowledgement.")
        sleep(.015)


def perform(target, capture, gesture, *, expected_size=None, background_only=False):
    """Caller holds the session and window locks. Never repeat an input on failure."""
    viewport = _viewport(target, background_only)
    pid, hwnd, client, screen = viewport
    width, height = client[2:]
    if expected_size is not None and expected_size != (width, height):
        raise TargetRuntimeError("bridge_viewport_changed", "Unexpected client resolution.",
                                 {"expected": expected_size, "actual": (width, height)})
    if any(x >= width or y >= height for x, y in gesture.points):
        raise TargetRuntimeError("bridge_point_invalid", "Point outside the game client.")

    def check_window():
        if _viewport(target, background_only) != viewport:
            raise TargetRuntimeError("bridge_viewport_changed", "Pointer target or geometry changed.")

    before = capture()
    if not before.frame_id or before.image_size != (width, height):
        raise TargetRuntimeError("bridge_frame_missing", "Expected a full client frame with an identifier.")
    check_window()
    hit = PointerGesture("hit", gesture.x, gesture.y)
    probe = hit.send(pid)
    check_window()
    no_path = (probe.get("ok") is False and probe.get("command") == "pointer_hit"
               and probe.get("reason") == "no_hit_path")
    if not no_path:
        _check_reply(probe, hit, screen)
    receipt = {
        "operation": gesture.operation, "pid": pid, "hwnd": hwnd, "size": [width, height],
        "before_frame_id": before.frame_id, "hit": not no_path and probe["path_count"] > 0,
        "game_effect_verified": False, "system_input": False,
    }
    if gesture.operation == "hit":
        return {**receipt, "reply": probe}
    if not receipt["hit"]:
        raise TargetRuntimeError("pointer_no_hit", "No hit path at the starting point.", receipt)
    scope = current_operation_scope()
    if scope is not None:
        scope.checkpoint()
    check_window()
    reply = gesture.send(pid)
    receipt["reply"] = reply
    acknowledged = monotonic()
    try:
        check_window()
        after = _post_frame(capture, before.frame_id, acknowledged)
        check_window()
        if after.image_size != (width, height):
            raise TargetRuntimeError("bridge_viewport_changed", "Post-action frame dimensions changed.")
        receipt["after_frame_id"] = after.frame_id
        _check_reply(reply, gesture, screen)
    except Exception as exc:
        raise TargetRuntimeError(
            "input_result_unknown", "Check the game before issuing another pointer gesture.",
            {**receipt, "cause": getattr(exc, "code", str(exc))},
        ) from exc
    return receipt
