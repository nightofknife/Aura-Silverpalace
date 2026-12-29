"""No real input devices, driver or game are needed for these tests."""
import asyncio
import struct
import unittest
from unittest.mock import Mock, call, patch

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.gamepad_actions import background_gamepad
from plans.silver_city.src.services import background_gamepad as gp


class GamepadTests(unittest.TestCase):
    def setUp(self):
        self.target = Mock(hwnd=11)
        self.target.binding.pid = 71
        self.target.binding.process_name = "SilverPalaceClient-Win64-Shipping.exe"
        self.target.binding.class_name = "UnrealWindow"
        self.capture = Mock(side_effect=[Mock(frame_id="a"), Mock(frame_id="b")])
        self.mocks = {}
        for mod, name in [
            (gp._Background, "_ensure_integrity_compatible"), (gp, "_mouse_state"),
            (gp.win32gui, "GetForegroundWindow"), (gp.win32gui, "GetWindowPlacement"),
            (gp.win32gui, "PostMessage"), (gp.win32process, "GetWindowThreadProcessId"),
            (gp, "VGamepadBackend"), (gp, "monotonic"), (gp, "sleep"),
            (gp.ctypes, "WinDLL"),
        ]:
            self.mocks[name] = self.enterContext(patch.object(mod, name))
        for name in ("SetForegroundWindow", "SetWindowPos", "SetWindowPlacement", "GetCursorPos",
                     "SetFocus", "SetActiveWindow", "BringWindowToTop"):
            self.enterContext(patch.object(gp.win32gui, name, side_effect=AssertionError(name)))
        self.mocks["GetWindowThreadProcessId"].side_effect = {11: (51, 71), 12: (52, 72), 13: (53, 73)}.__getitem__
        self.foreground = self.mocks["GetForegroundWindow"]
        self.foreground.return_value = 12
        self.mouse = self.mocks["_mouse_state"]
        self.mouse.return_value = (b"desktop", None)
        self.post = self.mocks["PostMessage"]
        self.now = 0.0
        self.mocks["monotonic"].side_effect = lambda: self.now
        self.mocks["sleep"].side_effect = self.advance
        self.backend = self.mocks["VGamepadBackend"]
        self.pad = self.backend.return_value
        self.state = (0, 0, 0)
        self.pad.press_button.side_effect = self.press
        self.pad.set_trigger.side_effect = self.trigger
        self.pad.reset.side_effect = self.reset
        self.read = self.mocks["WinDLL"].return_value.XInputGetState
        self.read.side_effect = self.device

    def advance(self, dt):
        self.now += dt

    def device(self, slot, buf):
        if slot != 0 or not self.backend.called or self.pad.device is None:
            return 1167
        struct.pack_into("<IHBBhhhh", buf, 0, 22, *self.state, 0, 0, 0, 0)
        return 0

    def press(self, key):
        self.state = ({"rb": 512, "lb": 256, "a": 4096, "dpad_down": 2}[key], 0, 0)

    def trigger(self, side, value):
        self.assertEqual(value, 1.0)
        self.state = {"left": (0, 255, 0), "right": (0, 0, 255)}[side]

    def reset(self):
        self.state = (0, 0, 0)

    def tap(self, key="lb"):
        return gp.tap_gamepad(self.target, self.capture, key, allow_system_gamepad=True)

    def error(self, code):
        with self.assertRaises(TargetRuntimeError) as raised:
            self.tap()
        self.assertEqual(raised.exception.code, code)
        return raised.exception.detail

    def assert_clean(self):
        self.pad.reset.assert_called_once()
        self.pad.close.assert_called_once()
        self.assertIsNone(self.pad.device)
        self.assertEqual(self.post.call_args_list, [
            call(11, gp.win32con.WM_ACTIVATEAPP, 1, 52),
            call(11, gp.win32con.WM_ACTIVATEAPP, 0, 52),
        ])

    def test_explicit_per_call_opt_in_before_binding(self):
        adapter = Mock()
        for value in (False, None, 1, "true"):
            with self.subTest(value=value), self.assertRaises(TargetRuntimeError) as raised:
                background_gamepad(adapter, {}, "a", value)
            self.assertEqual(raised.exception.code, "gamepad_opt_in_required")
        adapter.open_session.assert_not_called()

    def test_no_guide_sticks_or_arbitrary_sequences(self):
        for key in ("guide", "left_stick", "a,b", "", None):
            with self.subTest(key=key), self.assertRaises(TargetRuntimeError):
                self.tap(key)
        self.post.assert_not_called()
        self.backend.assert_not_called()

    def test_one_button_only_with_new_frame_and_without_claiming_game_effect(self):
        receipt = self.tap(" RB ")
        self.pad.press_button.assert_called_once_with("rb")
        self.assertTrue(receipt["released"] and receipt["detached"])
        self.assertFalse(receipt["startup_capture_released"])
        self.assertFalse(receipt["game_effect_verified"])
        self.assertEqual((receipt["before_frame_id"], receipt["after_frame_id"]), ("a", "b"))
        self.assert_clean()

    def test_trigger_reports_and_releases(self):
        self.tap("lt")
        self.pad.set_trigger.assert_called_once_with(side="left", value=1.0)
        self.pad.press_button.assert_not_called()
        self.assert_clean()

    def test_checked_sequence_reuses_one_controller_and_expires_after_exit(self):
        self.capture.side_effect = [Mock(frame_id=str(i)) for i in range(6)]
        with gp.gamepad_controls(self.target, self.capture, allow_system_gamepad=True) as buttons:
            self.assertNotIn("detached", buttons.tap("dpad_down"))
            buttons.tap("lt")
            self.assertEqual(buttons.tap("rt")["after_frame_id"], "5")
            self.pad.close.assert_not_called()
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.pad.reset.call_count, 3)
        self.backend.assert_called_once()
        self.pad.close.assert_called_once()
        self.assertIsNone(self.pad.device)
        with self.assertRaises(TargetRuntimeError) as raised:
            buttons.tap("a")
        self.assertEqual(raised.exception.code, "gamepad_scope_invalid")

    def test_check_failure_stops_the_sequence_even_when_caught_by_caller(self):
        self.capture.side_effect = [Mock(frame_id="1"), Mock(frame_id="1")]
        with gp.gamepad_controls(self.target, self.capture, allow_system_gamepad=True) as buttons:
            with self.assertRaises(TargetRuntimeError):
                buttons.tap("a")
            with self.assertRaises(TargetRuntimeError) as raised:
                buttons.tap("a")
            self.assertEqual(raised.exception.code, "gamepad_scope_invalid")
        self.pad.press_button.assert_called_once()
        self.assert_clean()

    def test_visual_check_exception_also_cleans_up(self):
        with self.assertRaisesRegex(ValueError, "wrong page"):
            with gp.gamepad_controls(self.target, self.capture, allow_system_gamepad=True) as buttons:
                buttons.tap("rb")
                raise ValueError("wrong page")
        self.assert_clean()

    def test_wrong_window_and_privilege_stop_before_attach(self):
        self.target.binding.process_name = "other.exe"
        self.error("gamepad_target_invalid")
        self.target.binding.process_name = "SilverPalaceClient-Win64-Shipping.exe"
        self.mocks["_ensure_integrity_compatible"].side_effect = TargetRuntimeError("input_integrity_mismatch", "no")
        self.error("input_integrity_mismatch")
        self.backend.assert_not_called()
        self.post.assert_not_called()

    def test_front_game_needs_no_activation_or_capture_change(self):
        self.foreground.return_value = 11
        self.mouse.return_value = (b"game", self.target.hwnd)
        receipt = self.tap()
        self.assertTrue(receipt["released"] and receipt["detached"])
        self.pad.press_button.assert_called_once_with("lb")
        self.post.assert_not_called()

    def test_minimized_stops_before_frame_dependent_tap(self):
        self.target.ensure_valid.side_effect = TargetRuntimeError("window_not_visible", "minimized")
        self.error("window_not_visible")
        self.backend.assert_not_called()
        self.post.assert_not_called()

    def test_existing_gamepad_is_untouched(self):
        self.read.side_effect = lambda slot, buf: 0 if slot == 3 else 1167
        self.error("gamepad_busy")
        self.backend.assert_not_called()
        self.post.assert_not_called()

    def test_controller_report_not_visible_stops_without_retry(self):
        self.pad.press_button.side_effect = None
        detail = self.error("input_result_unknown")
        self.assertEqual(detail["cause"], "gamepad_state_mismatch")
        self.pad.press_button.assert_called_once()
        self.assert_clean()

    def test_cancelled_while_pressed_resets_and_restores_notice(self):
        self.pad.press_button.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            self.tap()
        self.assert_clean()

    def test_user_takes_focus_during_press_no_deactivation_of_real_foreground(self):
        def switch(key):
            self.press(key)
            self.foreground.return_value = 11
            self.mouse.return_value = (b"game", self.target.hwnd)
        self.pad.press_button.side_effect = switch
        self.assertTrue(self.tap()["released"])
        self.post.assert_called_once_with(11, gp.win32con.WM_ACTIVATEAPP, 1, 52)
        self.pad.reset.assert_called_once()
        self.assertIsNone(self.pad.device)

    def test_window_switch_during_connect_uses_current_thread_for_notification(self):
        def switch(dt):
            self.advance(dt)
            self.foreground.return_value = 13
        self.mocks["sleep"].side_effect = switch
        self.assertTrue(self.tap()["released"])
        self.pad.press_button.assert_called_once_with("lb")
        self.assertEqual(self.post.call_args_list, [
            call(11, gp.win32con.WM_ACTIVATEAPP, 1, 53),
            call(11, gp.win32con.WM_ACTIVATEAPP, 0, 53),
        ])
        self.assertIsNone(self.pad.device)

    def test_clip_change_during_notification_stops_before_button(self):
        self.post.side_effect = lambda *args: setattr(self.mouse, "return_value", (b"changed", None))
        self.error("gamepad_window_changed")
        self.pad.press_button.assert_not_called()
        self.assertEqual(self.post.call_count, 2)
        self.assertIsNone(self.pad.device)

    def test_preexisting_capture_is_never_cancelled(self):
        self.mouse.return_value = (b"desktop", self.target.hwnd)
        self.error("gamepad_capture_conflict")
        self.backend.assert_not_called()
        self.post.assert_not_called()

    def test_cancel_only_new_capture_and_check_release_before_input(self):
        def receive(hwnd, message, value, thread):
            if message == gp.win32con.WM_ACTIVATEAPP and value:
                self.mouse.return_value = (b"desktop", hwnd)
            elif message == gp.win32con.WM_CANCELMODE:
                self.pad.press_button.assert_not_called()
                self.mouse.return_value = (b"desktop", None)

        self.post.side_effect = receive
        self.assertTrue(self.tap()["startup_capture_released"])
        self.assertEqual(self.post.call_args_list, [
            call(11, gp.win32con.WM_ACTIVATEAPP, 1, 52),
            call(11, gp.win32con.WM_CANCELMODE, 0, 0),
            call(11, gp.win32con.WM_ACTIVATEAPP, 0, 52),
        ])
        self.pad.press_button.assert_called_once_with("lb")

    def test_capture_persists_after_one_cancel(self):
        self.post.side_effect = lambda *args: setattr(self.mouse, "return_value", (b"desktop", 11))
        self.error("gamepad_capture_conflict")
        self.assertEqual(self.post.call_args_list.count(call(11, gp.win32con.WM_CANCELMODE, 0, 0)), 1)
        self.pad.press_button.assert_not_called()
        self.assertIsNone(self.pad.device)

    def test_capture_by_a_different_window_is_not_cancelled(self):
        self.post.side_effect = lambda *args: setattr(self.mouse, "return_value", (b"desktop", 99))
        self.error("gamepad_capture_conflict")
        self.assertEqual(self.post.call_count, 2)
        self.post.assert_any_call(11, gp.win32con.WM_ACTIVATEAPP, 0, 52)
        self.pad.press_button.assert_not_called()

    def test_initial_frame_missing_does_not_send_button(self):
        self.capture.side_effect = [Mock(frame_id=None)]
        self.error("bridge_frame_missing")
        self.pad.press_button.assert_not_called()
        self.assertEqual(self.post.call_count, 2)
        self.assertIsNone(self.pad.device)

    def test_stalled_frame_is_inconclusive_and_never_replayed(self):
        self.capture.side_effect = [Mock(frame_id="same"), Mock(frame_id="same")]
        detail = self.error("input_result_unknown")
        self.assertEqual(detail["cause"], "bridge_frame_stalled")
        self.pad.press_button.assert_called_once()
        self.assert_clean()

    def test_close_exception_still_releases_device_reference(self):
        self.pad.close.side_effect = RuntimeError("reset error")
        self.error("input_result_unknown")
        self.assert_clean()
