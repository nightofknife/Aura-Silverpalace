"""Direct, synchronous UMG access for a bound SilverCityWindow. No capture or input fallback."""
from dataclasses import dataclass
from math import isfinite
from time import monotonic, sleep

from packages.aura_core.scheduler.operation_scope import current_operation_scope
from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io, umg_query


_REJECTIONS = {
    "X/root", "X/overflow", "X/ambiguous", "X/stale", "X/missing",
    "X/not_button", "X/disabled", "X/label", "X/bounds", "X/blocked",
}


@dataclass(frozen=True)
class Panel:
    layer: str
    kind: str
    name: str
    z: int
    rank: int


@dataclass(frozen=True)
class Widget:
    kind: str
    visible: bool
    enabled: bool
    bounds: tuple[float, float, float, float]
    text: str | None


def _widget(row):
    if row == "-":
        return None
    kind, visible, enabled, left, top, width, height, text = row.split(",")
    bounds = tuple(map(float, (left, top, width, height)))
    if visible not in ("0", "1") or enabled not in ("0", "1") or not all(map(isfinite, bounds)):
        raise ValueError
    return Widget(umg_query.identifier(kind), visible == "1", enabled == "1", bounds,
                  None if text == "-" else bytes.fromhex(text).decode())


def _panels(rows):
    result = []
    for row in rows:
        layer, kind, name, z, rank = row.split(",")
        result.append(Panel(umg_query.identifier(layer), umg_query.identifier(kind),
                            umg_query.identifier(name), int(z), int(rank)))
    if len(result) > 48 or len(set(result)) != len(result):
        raise ValueError
    return tuple(sorted(result, key=lambda p: (p.z, p.rank), reverse=True))


def _paths(rows, prefix):
    result = {}
    for row in rows:
        path, kind = row.split(",")
        umg_query.path_literal(path, allow_index=True)
        key = path.split(".")[-1]
        if path in result or len(result) >= 64 or not (key.isdecimal() or key.startswith(prefix)):
            raise ValueError
        result[path] = umg_query.identifier(kind)
    return result


class UmgClient:
    """Use panels from this client. Only trusted plan code should choose a button and label."""

    def __init__(self, target):
        self.target = target
        self._binding = (target.binding.pid, target.binding.hwnd)
        self._check()
        self._issued = set()

    def _check(self):
        scope = current_operation_scope()
        if scope is not None:
            scope.checkpoint()
        self.target.ensure_valid()
        binding = self.target.binding
        if (binding.pid, binding.hwnd) != self._binding:
            raise TargetRuntimeError("umg_target_changed", "UMG target changed.")

    def _request(self, panel=None, paths=(), *, label=None, click=False, prefix=None):
        if panel is not None and (type(panel) is not Panel or panel not in self._issued):
            raise TargetRuntimeError("umg_stale", "Use a panel from the latest query on this client.")
        data = umg_query.command(panel, paths, label=label, click=click, prefix=prefix)
        self._check()
        if click and self.target.is_foreground():
            raise TargetRuntimeError("umg_foreground", "Background operation requires an unfocused window.")
        reply = bridge_io.exchange(self._binding[0], data, operation="umg_click" if click else "umg_read",
                                   kind="umg", timeout_ms=1100, mutating=click)
        try:
            self._check()
        except TargetRuntimeError as exc:
            if click:
                raise TargetRuntimeError("input_result_unknown", "Target lost after dispatch. Do not resend.") from exc
            raise
        value = reply.get("result") if isinstance(reply, dict) and reply.get("ok") is True else None
        if isinstance(value, str):
            if value in _REJECTIONS:
                raise TargetRuntimeError("umg_" + value[2:], "UMG precondition failed. No click sent.")
            if label is not None and value == ("dispatched" if click else "ready"):
                return
            if label is None:
                header, *rows = value.split("|")
                try:
                    if panel is None and header == "panels":
                        return _panels(rows)
                    if prefix is not None and header == "paths":
                        return _paths(rows, prefix)
                    if panel is not None and prefix is None and header == "widgets" and len(rows) == len(paths):
                        return tuple(map(_widget, rows))
                except ValueError:
                    pass
        if click:
            raise TargetRuntimeError("input_result_unknown", "UMG click outcome is unknown. Do not resend.")
        raise TargetRuntimeError("umg_read_failed", "Invalid UMG response.")

    def panels(self) -> tuple[Panel, ...]:
        self._issued.clear()
        panels = self._request()
        self._issued = set(panels)
        return panels

    def panel(self, kind: str) -> Panel:
        umg_query.identifier(kind)
        matches = [p for p in self.panels() if p.kind == kind]
        if len(matches) != 1:
            raise TargetRuntimeError("umg_ambiguous" if matches else "umg_missing",
                                     "Expected exactly one attached panel of this class.")
        return matches[0]

    def read(self, panel: Panel, *paths: str) -> tuple[Widget | None, ...]:
        """Read up to twelve paths on one game tick. Bounds use viewport pixels (x, y, w, h)."""
        if not paths:
            raise ValueError("Expected a UMG path.")
        return self._request(panel, paths)

    def discover(self, panel: Panel, prefix: str) -> dict[str, str]:
        """Return resolved paths and classes of visible widgets with this name prefix."""
        umg_query.identifier(prefix)
        return self._request(panel, prefix=prefix)

    def check_button(self, panel: Panel, path: str, *, label: str):
        """Exercise the same guards as click without including an action in the request."""
        if label is None:
            raise ValueError("Missing button label.")
        self._request(panel, (path,), label=label)

    def click(self, panel: Panel, path: str, *, label: str, timeout=3.0, expect_panel=None):
        """Send once. Confirm the old panel left, optionally requiring a new destination."""
        if type(timeout) not in (float, int) or not .1 <= timeout <= 10:
            raise ValueError("Expected 0.1–10 seconds.")
        if expect_panel is not None:
            umg_query.identifier(expect_panel)

        with self.target.operation():
            try:
                self._request(panel, (path,), label=label, click=True)
            finally:
                self._issued.clear()
            deadline = monotonic() + timeout
            while monotonic() < deadline:
                try:
                    current = self.panels()
                except TargetRuntimeError as exc:
                    raise TargetRuntimeError("input_result_unknown", "Cannot verify UMG transition. Do not resend.") from exc
                departed = all(p.name != panel.name for p in current)
                arrived = expect_panel is None or sum(p.kind == expect_panel for p in current) == 1
                busy = any(p.name == "Image_DisableInput" or p.layer == "CanvasPanel_LayerLoading"
                           for p in current)
                if departed and arrived and not busy and monotonic() <= deadline:
                    return current
                sleep(.08)
        raise TargetRuntimeError("input_result_unknown", "Transition not confirmed in time. Do not resend.")
