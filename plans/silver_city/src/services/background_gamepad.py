"""Opt-in Xbox UI taps for the windowed Silver Palace client.

The device is visible system-wide. Window messages target only the bound game.
Never focus a window, change cursor state or replay an uncertain input.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import struct
from threading import get_ident
from time import monotonic, sleep

import pywintypes
import win32con
import win32gui
import win32process

from packages.aura_core.scheduler.operation_scope import current_operation_scope

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import RuntimeGamepadConfig
from ....aura_base.src.platform.windows.gamepad_backends import VGamepadBackend
from ....aura_base.src.platform.windows.input_backends import BaseWindowsInputBackend


_BUTTONS = {
    "dpad_up": 1, "dpad_down": 2, "dpad_left": 4, "dpad_right": 8,
    "lb": 0x100, "rb": 0x200, "a": 0x1000, "b": 0x2000,
}
_TRIGGERS = {"lt": "left", "rt": "right"}
_NEUTRAL = (0, 0, 0)
_NO_DEVICE = 1167


def _require_opt_in(allow_system_gamepad):
    if allow_system_gamepad is not True:
        raise TargetRuntimeError(
            "gamepad_opt_in_required", "This task creates a system-wide controller. Set allow_system_gamepad=true."
        )


def validate_request(button, allow_system_gamepad):
    _require_opt_in(allow_system_gamepad)
    return _button_name(button)


def _button_name(button):
    key = button.strip().lower() if isinstance(button, str) else ""
    if key not in _BUTTONS and key not in _TRIGGERS:
        raise TargetRuntimeError("gamepad_button_invalid", "Expected a supported Xbox UI button.")
    return key


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
        ("menu", wintypes.HWND), ("move", wintypes.HWND), ("caret", wintypes.HWND),
        ("rect", wintypes.RECT),
    ]


def _mouse_state(thread_id):
    # Observe capture and clipping only. A user can move the pointer freely.
    info = _GuiThreadInfo()
    info.cbSize = ctypes.sizeof(info)
    clip = wintypes.RECT()
    user32 = ctypes.windll.user32
    if (not user32.GetGUIThreadInfo(thread_id, ctypes.byref(info))
            or not user32.GetClipCursor(ctypes.byref(clip))):
        raise TargetRuntimeError("gamepad_capture_conflict", "Could not confirm free mouse input.")
    return bytes(clip), info.capture


def _foreground():
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None, 0, 0
    thread, pid = win32process.GetWindowThreadProcessId(hwnd)
    return hwnd, thread, pid


def _post(target, message, value=0, thread=0):
    target.ensure_alive()
    try:
        win32gui.PostMessage(target.hwnd, message, value, thread)
    except pywintypes.error as exc:
        if exc.winerror == 5:
            raise TargetRuntimeError("bridge_access_denied", "Run Aura at the game's privilege level.") from exc
        raise TargetRuntimeError("gamepad_message_failed", str(exc)) from exc


class _Background(BaseWindowsInputBackend):
    backend_name = "silver_city_gamepad"

    def __init__(self, target):
        super().__init__(target, {"focus_before_input": False})
        target.ensure_valid()
        binding = target.binding
        if (binding.class_name != "UnrealWindow" or not binding.pid
                or (binding.process_name or "").lower() != "silverpalaceclient-win64-shipping.exe"):
            raise TargetRuntimeError("gamepad_target_invalid", "Expected the Silver Palace game window.")
        self._ensure_integrity_compatible()
        self.thread = win32process.GetWindowThreadProcessId(target.hwnd)[0]
        self.front = _foreground()
        self.clip, capture = _mouse_state(self.thread)
        if capture and (capture != target.hwnd or self.front[2] != binding.pid):
            raise TargetRuntimeError("gamepad_capture_conflict", "The game already has mouse capture.")
        self.capture_released = False
        self.placement = win32gui.GetWindowPlacement(target.hwnd)
        self.check()

    def check(self, *, starting=False):
        scope = current_operation_scope()
        if scope is not None:
            scope.checkpoint()
        self.target.ensure_valid()
        front = _foreground()
        clip, capture = _mouse_state(self.thread)
        # Windows can change the clip rectangle when switching applications.
        if front != self.front:
            self.front, self.clip = front, clip
        if win32gui.GetWindowPlacement(self.target.hwnd) != self.placement or clip != self.clip:
            raise TargetRuntimeError("gamepad_window_changed", "Window placement or mouse state changed.")
        if capture == self.target.hwnd and front[2] == self.target.binding.pid:
            return False  # Never cancel the foreground player's mouse capture.
        if capture and (not starting or capture != self.target.hwnd):
            raise TargetRuntimeError("gamepad_capture_conflict", "Mouse capture is not free.")
        return bool(capture)

    def wait(self, seconds):
        deadline = monotonic() + seconds
        while True:
            self.check()
            remaining = deadline - monotonic()
            if remaining <= 0:
                return
            sleep(min(remaining, 0.025))

    def _settle(self):
        # The Q/E UI may take capture in response to WM_ACTIVATEAPP. Only
        # cancel a new capture owned by this exact HWND and verify its release.
        deadline = monotonic() + 0.4
        while monotonic() < deadline:
            if self.check(starting=True):
                _post(self.target, win32con.WM_CANCELMODE)
                release_deadline = monotonic() + 0.15
                while self.check(starting=True):
                    if monotonic() >= release_deadline:
                        raise TargetRuntimeError("gamepad_capture_conflict", "The game retained mouse capture.")
                    sleep(0.005)
                self.capture_released = True
                self.wait(max(0.15, deadline - monotonic()))
                break
            sleep(0.005)
        self.check()

    @contextmanager
    def notify(self):
        self.check()
        if not self.front[0] or self.front[2] == self.target.binding.pid:
            # Windows already activated the game. Never synthesize activation
            # or cancel the player's mouse capture for an active client.
            yield
            return
        _post(self.target, win32con.WM_ACTIVATEAPP, 1, self.front[1])
        try:
            self._settle()
            yield
        finally:
            # Do not deactivate a game the user actually brought to the front.
            self.target.ensure_alive()
            hwnd = win32gui.GetForegroundWindow()
            thread, pid = win32process.GetWindowThreadProcessId(hwnd) if hwnd else (0, 0)
            if pid != self.target.binding.pid:
                _post(self.target, win32con.WM_ACTIVATEAPP, 0, thread)


class _XInput:
    def __init__(self):
        self._read = ctypes.WinDLL("xinput1_4").XInputGetState

    def states(self):
        states = {}
        data = ctypes.create_string_buffer(16)
        for index in range(4):
            status = self._read(index, data)
            if status == 0:
                states[index] = struct.unpack_from("<HBB", data, 4)
            elif status != _NO_DEVICE:
                raise TargetRuntimeError("gamepad_state_unavailable", f"XInput error {status}.")
        return states

    def require(self, index, expected):
        if self.states() != {index: expected}:
            raise TargetRuntimeError("gamepad_state_mismatch", "Unexpected XInput device or controller state.")


@contextmanager
def _connected(background):
    xi = _XInput()
    if xi.states():
        raise TargetRuntimeError("gamepad_busy", "Disconnect existing XInput controllers before this test.")
    pad = VGamepadBackend(RuntimeGamepadConfig(enabled=True, device_type="xbox360"))
    try:
        # The client can see a hot-plug several frames later than XInput.
        background.wait(2.6)
        states = xi.states()
        if len(states) != 1 or next(iter(states.values())) != _NEUTRAL:
            raise TargetRuntimeError("gamepad_connection_failed", "Expected exactly one neutral Xbox controller.")
        yield pad, xi, next(iter(states))
    finally:
        try:
            pad.close()
        finally:
            # VGamepadBackend.close resets the report. vgamepad 0.2.0 removes
            # the ViGEm target on destruction of its VX360Gamepad object.
            pad.device = None
        deadline = monotonic() + 2.0
        while xi.states():
            if monotonic() >= deadline:
                raise TargetRuntimeError("gamepad_disconnect_unknown", "An XInput controller is still connected.")
            sleep(0.05)


def _press(pad, xi, index, key, background):
    xi.require(index, _NEUTRAL)
    background.check()
    try:
        if key in _TRIGGERS:
            pad.set_trigger(side=_TRIGGERS[key], value=1.0)
            expected = (0, 255, 0) if key == "lt" else (0, 0, 255)
        else:
            pad.press_button(key)
            expected = (_BUTTONS[key], 0, 0)
        background.wait(0.055)
        xi.require(index, expected)
        background.wait(0.135 if key in ("lb", "rb") else 0.055)
    finally:
        pad.reset()
    xi.require(index, _NEUTRAL)
    background.wait(0.45)


def _uncertain(key, exc):
    return TargetRuntimeError(
        "input_result_unknown", "Check the game before sending another button.",
        {"button": key, "cause": getattr(exc, "code", str(exc))},
    )


class _Buttons:
    """Valid only on the thread that holds the window mutex, inside the with block."""

    def __init__(self, background, link, capture):
        self._background = background
        self._link = link
        self._capture = capture
        self._owner = get_ident()

    def tap(self, button):
        if self._owner != get_ident():
            raise TargetRuntimeError("gamepad_scope_invalid", "No live controller on this thread.")
        key = _button_name(button)
        # Invalidate before input so a cancelled or failed action cannot be
        # continued by catching the exception inside the same device lease.
        self._owner = None
        self._background.check()
        before = self._capture()
        if not before.frame_id:
            raise TargetRuntimeError("bridge_frame_missing", "Missing initial frame identifier.")
        self._background.check()
        try:
            _press(*self._link, key, self._background)
            after = self._capture()
            if not after.frame_id or after.frame_id == before.frame_id:
                raise TargetRuntimeError("bridge_frame_stalled", "No new frame after controller release.")
            self._background.check()
        except Exception as exc:
            raise _uncertain(key, exc) from exc
        self._owner = get_ident()
        return {
            "button": key, "system_gamepad": True, "released": True,
            "startup_capture_released": self._background.capture_released,
            "before_frame_id": before.frame_id, "after_frame_id": after.frame_id, "game_effect_verified": False,
        }


@contextmanager
def gamepad_controls(target, capture, *, allow_system_gamepad=False):
    """Keep the verified Xbox device and notifications scoped to one UI interaction."""
    _require_opt_in(allow_system_gamepad)
    buttons = None
    try:
        background = _Background(target)
        with _connected(background) as link, background.notify():
            buttons = _Buttons(background, link, capture)
            try:
                yield buttons
            finally:
                buttons._owner = None
        background.check()
    except Exception as exc:
        if buttons is not None or isinstance(exc, TargetRuntimeError):
            raise
        raise TargetRuntimeError("gamepad_unavailable", str(exc)) from exc


def tap_gamepad(target, capture, button, *, allow_system_gamepad=False):
    """Run a single opt-in tap under the session's window mutex."""
    key = validate_request(button, allow_system_gamepad)
    receipt = None
    try:
        with gamepad_controls(target, capture, allow_system_gamepad=allow_system_gamepad) as buttons:
            receipt = buttons.tap(key)
    except Exception as exc:
        if receipt is not None:
            raise _uncertain(key, exc) from exc
        raise
    return {**receipt, "detached": True}
