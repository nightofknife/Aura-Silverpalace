"""Bound game window with separate state and rendered-viewport requirements."""
from contextlib import contextmanager
from time import monotonic, sleep

import pywintypes
import win32api
import win32con
import win32event
import win32gui

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.windows.dpi import physical_pixel_context
from ....aura_base.src.platform.windows.window_target import WindowRecoveryResult, WindowTarget


class SilverCityWindow(WindowTarget):
    """State-driven tasks use ensure_available(). Pixel operations require ensure_valid()."""

    def is_minimized(self):
        self.ensure_alive()
        return bool(win32gui.IsIconic(self.hwnd))

    def ensure_available(self, operation="runtime_operation"):
        if self.is_minimized() and win32gui.IsWindowVisible(self.hwnd):
            return WindowRecoveryResult()
        return super().ensure_available(operation)

    @contextmanager
    def operation(self):
        # A second CLI process must not mistake our temporary render window for
        # a normal window, or minimize it in the middle of another capture.
        name = f"Local\\Aura.SilverCity.{self.binding.pid}.{self.hwnd}"
        mutex = win32event.CreateMutex(None, False, name)
        try:
            status = win32event.WaitForSingleObject(mutex, 3000)
            if status not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
                raise TargetRuntimeError("bridge_busy", "Another Silver Palace operation is still running.")
            try:
                self.ensure_alive()
                yield
            finally:
                win32event.ReleaseMutex(mutex)
        finally:
            mutex.Close()

    @contextmanager
    def render_offscreen(self):
        """Caller holds operation(). Restore the original placement even on a WGC error."""
        with physical_pixel_context():
            original = win32gui.GetWindowPlacement(self.hwnd)
            flags, _, small, large, normal = original
            if not self.is_minimized() or flags & win32con.WPF_RESTORETOMAXIMIZED:
                raise TargetRuntimeError("bridge_placement_unsupported", "Expected a minimized windowed game.")
            if self.is_foreground():
                raise TargetRuntimeError("bridge_foreground_conflict", "Minimized game still owns foreground focus.")
            left, top, right, bottom = normal
            if right <= left or bottom <= top:
                raise TargetRuntimeError("bridge_placement_invalid", "Invalid saved window bounds.")
            # Windows clamps a completely detached restore rectangle onto the
            # desktop. Touch the left work-area edge with the non-client border.
            monitor = min(win32api.EnumDisplayMonitors(), key=lambda item: item[2][0])
            info = win32api.GetMonitorInfo(monitor[0])
            edge = info["Monitor"][0]
            if info["Work"][0] != edge:
                raise TargetRuntimeError("bridge_placement_unsupported", "Left work area is inset from the desktop.")
            y = max(info["Monitor"][1], min(top, info["Monitor"][3] - 1))
            parked = (edge - (right - left), y, edge, y + bottom - top)
            # Only change the saved desktop position while iconic. Combining the
            # move and show in one call can expose the old position for a frame.
            park_minimized = (0, win32con.SW_SHOWMINNOACTIVE, small, large, parked)
            self._place(park_minimized)
            try:
                if win32gui.GetWindowPlacement(self.hwnd)[4] != parked or not self.is_minimized():
                    raise TargetRuntimeError("bridge_placement_changed", "Windows adjusted the parked position.")
                self._place((0, win32con.SW_SHOWNOACTIVATE, small, large, parked))
                deadline = monotonic() + 0.8
                while self.is_minimized() and monotonic() < deadline:
                    sleep(0.01)
                self.ensure_valid()
                self._verify_parked(edge)
                yield
                self._verify_parked(edge)
            finally:
                self.ensure_alive()
                try:
                    if not self.is_minimized():
                        self._place(park_minimized)
                finally:
                    self._place((flags, win32con.SW_SHOWMINNOACTIVE, small, large, normal))
                if not self.is_minimized() or win32gui.GetWindowPlacement(self.hwnd)[4] != normal:
                    raise TargetRuntimeError("bridge_restore_failed", "Original minimized placement was not restored.")

    def _verify_parked(self, edge):
        if self.is_foreground() or win32gui.GetWindowRect(self.hwnd)[2] > edge:
            raise TargetRuntimeError("bridge_placement_changed", "Game did not remain outside the desktop.")

    def _place(self, placement):
        self.ensure_alive()
        try:
            win32gui.SetWindowPlacement(self.hwnd, placement)
        except pywintypes.error as exc:
            if exc.winerror == 5:
                raise TargetRuntimeError(
                    "bridge_access_denied", "Windows denied window placement. Run Aura at the game's privilege level."
                ) from exc
            raise TargetRuntimeError("bridge_placement_failed", str(exc)) from exc
