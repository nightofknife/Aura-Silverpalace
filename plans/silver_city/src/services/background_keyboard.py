"""Targeted keyboard messages. No activation, system input or automatic retries."""
from time import sleep

import pywintypes
import win32api
import win32con
import win32gui

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.windows.input_backends import BaseWindowsInputBackend, _resolve_vk_code


def _virtual_key(key):
    # The game's sprint binding distinguishes left Shift from generic Shift.
    if key == "left_shift":
        return win32con.VK_LSHIFT
    return _resolve_vk_code(key)


class BackgroundKeyboard(BaseWindowsInputBackend):
    backend_name = "window_message"

    def __init__(self, target, key_hold_ms, key_interval_ms):
        super().__init__(target, {"focus_before_input": False, "key_interval_ms": key_interval_ms})
        self._hold = max(1, int(key_hold_ms)) / 1000
        self._ensure_integrity_compatible()

    def _post(self, vk, down):
        self.target.ensure_alive()
        scan = win32api.MapVirtualKey(vk, 0)
        if not scan:
            raise TargetRuntimeError("keycode_unsupported", f"No Windows scan code for {vk}.")
        # Bits 0..15 are repeat count, 16..23 scan code, 24 extended key.
        param = 1 | (scan << 16)
        if win32con.VK_PRIOR <= vk <= win32con.VK_DOWN or vk == win32con.VK_DELETE:
            param |= 1 << 24
        if not down:
            # Signed representation of bits 30 and 31 (previous state and transition).
            param -= 1 << 30
        try:
            win32gui.PostMessage(
                self.target.hwnd, win32con.WM_KEYDOWN if down else win32con.WM_KEYUP, vk, param
            )
        except pywintypes.error as exc:
            raise TargetRuntimeError("bridge_key_failed", str(exc), {"vk": vk, "down": down}) from exc

    def key_down(self, key):
        if not isinstance(key, str) or not key.isascii():
            raise TargetRuntimeError("keycode_unsupported", "Expected a Windows key name.")
        vk = _virtual_key(key)
        if vk in self._held_keys:
            raise TargetRuntimeError("bridge_key_held", f"Already holding {key}.")
        self._post(vk, True)
        self._held_keys.add(vk)

    def key_up(self, key):
        vk = _virtual_key(key)
        if vk in self._held_keys:
            self._post(vk, False)
            self._held_keys.remove(vk)

    def press_key(self, key, presses=1, interval=None):
        count = int(presses)
        if count < 1:
            raise TargetRuntimeError("key_count_invalid", "Expected at least one key press.")
        for i in range(count):
            if i:
                sleep(self._resolve_interval(interval))
            self.key_down(key)
            try:
                sleep(self._hold)
            finally:
                self.key_up(key)

    def release_all(self):
        return self._release_tracked(None, lambda vk: self._post(vk, False))
