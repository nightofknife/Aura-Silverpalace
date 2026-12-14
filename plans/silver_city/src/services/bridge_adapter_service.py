"""Silver Palace WGC snapshots and targeted input hosted outside the game."""
from contextlib import contextmanager
from dataclasses import replace
from threading import RLock
from time import monotonic, sleep

from packages.aura_core.api import service_info
from ....aura_base.src.platform.contracts import CaptureResult, TargetRuntimeError
from ....aura_base.src.platform.runtime_config import ResolvedRuntimeConfig
from ....aura_base.src.platform.windows.capture_backends import WindowsWgcCaptureBackend

from .accessible_button import invoke_button, probe_buttons
from .background_gamepad import gamepad_controls, tap_gamepad
from .background_keyboard import BackgroundKeyboard
from .background_window import SilverCityWindow


@service_info(alias="bridge_adapter", public=False, singleton=True,
              description="白银之城窗口取帧、后台按钮、按键和可选的手柄操作")
class SilverCityBridgeAdapter:
    def open_session(self, resolved_config: ResolvedRuntimeConfig):
        config = resolved_config.target
        if config.visibility_recovery.enabled or not config.require_visible:
            raise TargetRuntimeError("bridge_target_invalid", "A visible window without recovery is required.")
        target = SilverCityWindow.create(config)
        capture = WindowsWgcCaptureBackend(target, resolved_config.capture.provider_options("windows"))
        return SilverCitySession(target, capture, resolved_config)


class SilverCitySession:
    def __init__(self, target: SilverCityWindow, capture: WindowsWgcCaptureBackend, config: ResolvedRuntimeConfig):
        self.target = target
        self._capture = capture
        self._lock = RLock()
        self._closed = False
        self._minimized_snapshot = config.capture.windows.get("minimized_snapshot") is True
        self._viewport = None
        self._keyboard = None
        self._buttons_enabled = config.input.windows.get("accessible_buttons") is True
        self._poco_guard = config.input.windows.get("poco_button_guard") is True
        self._buttons = None
        self._input_error = TargetRuntimeError("bridge_read_only", "Background keyboard is disabled.")
        if config.input.windows.get("background_keyboard") is True:
            try:
                self._keyboard = BackgroundKeyboard(
                    target, config.input.windows.get("key_hold_ms", 100), config.input.key_interval_ms
                )
            except TargetRuntimeError as exc:
                # A lower-integrity client can still read a normal WGC window.
                self._input_error = exc
                self._buttons_enabled = False

    def close(self):
        with self._lock:
            if not self._closed:
                try:
                    self.release_all()
                finally:
                    self._closed = True
                    self._capture.close()

    def ensure_ready(self):
        if self._closed:
            raise TargetRuntimeError("bridge_closed", "The capture session is closed.")
        self.target.ensure_available()

    def get_client_rect(self):
        with self._lock:
            self.ensure_ready()
            if self.target.is_minimized():
                if not self._minimized_snapshot:
                    raise TargetRuntimeError("window_not_visible", "Minimized snapshots are disabled.")
                if self._viewport is None:
                    self.capture()
                return self._viewport
            return self.target.get_client_rect()

    def capture(self, rect=None) -> CaptureResult:
        with self._lock, self.target.operation():
            self.ensure_ready()
            if not self.target.is_minimized():
                frame = self._read_frame(rect)
            else:
                if not self._minimized_snapshot:
                    raise TargetRuntimeError("window_not_visible", "Minimized snapshots are disabled.")
                with self.target.render_offscreen():
                    frame = self._read_offscreen(rect)
            self._viewport = frame.window_rect
            return frame

    def _read_offscreen(self, rect):
        # A minimized WGC stream may retain the old desktop preview. Start a
        # fresh session and require a second frame from the same stream.
        self._capture.reset_after_target_recovery()
        first = self._read_frame(rect)
        deadline = monotonic() + 1.0
        while True:
            sleep(0.02)
            frame = self._read_frame(rect)
            if frame.frame_id and first.frame_id and frame.frame_id != first.frame_id:
                if frame.frame_id.rpartition(":")[0] == first.frame_id.rpartition(":")[0]:
                    return replace(frame, quality_flags=[*frame.quality_flags, "offscreen_snapshot"])
                first = frame
            if monotonic() >= deadline:
                raise TargetRuntimeError("bridge_frame_stalled", "No new frame after offscreen restore.")

    def _read_frame(self, rect):
        for _ in range(2):
            frame = self._capture.capture(rect)
            if self.target.get_client_rect() != frame.window_rect:
                raise TargetRuntimeError("bridge_viewport_changed", "Window geometry changed during capture.")
            if not frame.success or frame.image is None or frame.captured_at_monotonic is None:
                raise TargetRuntimeError("bridge_frame_missing", frame.error_message or "Missing WGC frame.")
            age_ms = (monotonic() - frame.captured_at_monotonic) * 1000
            if not frame.stale and age_ms <= self._capture.max_stale_ms:
                return replace(frame, backend="bridge")
        raise TargetRuntimeError("bridge_frame_stale", "WGC frame exceeded max_stale_ms.")

    def get_pixel_color_at(self, x, y):
        return tuple(map(int, self.capture((x, y, 1, 1)).image[0, 0]))

    def self_check(self):
        with self._lock:
            start = monotonic()
            frame = self.capture()
            elapsed_ms = round((monotonic() - start) * 1000, 2)
            self._buttons = None
            capabilities = self.capabilities()
            input_health = self._keyboard is not None or capabilities["accessible_button"]
            return {
                "ok": True,
                "target": self.target.to_summary(),
                "capture": {
                    "ok": True, "backend": "wgc", "frame_id": frame.frame_id,
                    "generation": frame.frame_generation, "size": frame.image_size,
                    "offscreen_snapshot": "offscreen_snapshot" in frame.quality_flags,
                    "elapsed_ms": elapsed_ms,
                },
                "input": {
                    "ok": input_health,
                    "keyboard": ({"ok": True, "backend": "window_message"} if self._keyboard
                                 else {"ok": False, **self._input_error.to_dict()}),
                    "buttons": self._buttons or {"ok": False, "code": "disabled"},
                    "poco_button_guard": self._poco_guard,
                    **({} if input_health else self._input_error.to_dict()),
                },
                "capabilities": capabilities,
            }

    def list_capture_backends(self):
        return {"available": ["bridge"], "enabled": ["bridge"], "default": "bridge", "configured": True}

    def set_capture_backend(self, backend):
        if backend != "bridge":
            raise TargetRuntimeError("backend_runtime_switch_unsupported", "Only bridge capture is available.")

    def capabilities(self):
        with self._lock:
            if self._closed:
                raise TargetRuntimeError("bridge_closed", "The capture session is closed.")
            if self._buttons_enabled and self._buttons is None:
                self._buttons = probe_buttons(self.target)
            buttons = bool(self._buttons and self._buttons["ok"])
            return {
                "absolute_pointer": False, "relative_look": False, "text_input": False,
                "accessible_button": buttons, "keyboard": self._keyboard is not None,
                "background_input": self._keyboard is not None or buttons,
            }

    def click(self, x=None, y=None, *, button="left", clicks=1, interval=None):
        if not self._buttons_enabled or button != "left" or clicks != 1 or x is None or y is None:
            raise TargetRuntimeError("input_capability_unsupported", "Expected one left button action at (x,y).")
        with self._lock, self.target.operation():
            self.ensure_ready()
            invoke_button(self.target, x, y, poco_guard=self._poco_guard)

    def _keys(self):
        self.ensure_ready()
        if self._keyboard is None:
            raise self._input_error
        return self._keyboard

    def press_key(self, key, presses=1, interval=None):
        with self._lock, self.target.operation():
            self._keys().press_key(key, presses, interval)

    def tap_gamepad(self, button, *, allow_system_gamepad=False):
        with self._lock, self.target.operation():
            self.ensure_ready()
            return tap_gamepad(self.target, self._gamepad_frame, button,
                               allow_system_gamepad=allow_system_gamepad)

    @contextmanager
    def gamepad(self, *, allow_system_gamepad=False):
        with self._lock, self.target.operation():
            self.ensure_ready()
            with gamepad_controls(self.target, self._gamepad_frame,
                                  allow_system_gamepad=allow_system_gamepad) as buttons:
                yield buttons

    def _gamepad_frame(self):
        # Never restore a minimized game during input, even when the separate
        # minimized snapshot option is enabled for standalone screenshots.
        self.ensure_ready()
        self.target.ensure_valid()
        return self._read_frame(None)

    def key_down(self, key):
        with self._lock, self.target.operation():
            self._keys().key_down(key)

    def key_up(self, key):
        with self._lock:
            if self._keyboard:
                self._keyboard.key_up(key)

    def release_all(self):
        with self._lock:
            if self._keyboard:
                return self._keyboard.release_all()

    def _unsupported(self, *args, **kwargs):
        raise TargetRuntimeError("input_capability_unsupported", "No system pointer or keyboard fallback.")

    focus = focus_with_input = test_focus_activation = _unsupported
    move_to = move_relative = mouse_down = mouse_up = drag_to = scroll = _unsupported
    type_text = look_delta = look_hold = _unsupported
