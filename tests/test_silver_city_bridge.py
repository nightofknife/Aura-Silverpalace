import unittest
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from pathlib import Path
from time import monotonic
from unittest.mock import Mock, patch

import numpy as np
import yaml

from plans.aura_base.src.platform.contracts import CaptureResult, TargetRuntimeError
from plans.aura_base.src.platform.runtime_config import resolve_runtime_config
from plans.silver_city.src.services import bridge_adapter_service as bridge
from plans.silver_city.src.services import background_keyboard as keys
from plans.silver_city.src.services import background_window as window
from plans.silver_city.src.services import accessible_button as buttons


def plan_config():
    path = Path(__file__).resolve().parents[1] / "plans/silver_city/config.yaml"
    return resolve_runtime_config(yaml.safe_load(path.read_text(encoding="utf-8")))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(no_desktop_input())
        self.target = Mock()
        self.target.is_minimized.return_value = False
        self.target.operation.side_effect = nullcontext
        self.target.render_offscreen.side_effect = nullcontext
        self.target.get_client_rect.return_value = (0, 0, 320, 180)
        self.target.to_summary.return_value = {"pid": 42, "hwnd": 100}
        self.backend = Mock(max_stale_ms=100)
        self.frame = CaptureResult(
            success=True, image=np.array([[[3, 7, 11]]], dtype=np.uint8),
            window_rect=(0, 0, 320, 180), frame_id="stream:4", frame_generation=4,
            captured_at_monotonic=monotonic(), backend="wgc",
        )
        self.backend.capture.return_value = self.frame
        config = plan_config()
        legacy = replace(config, input=replace(config.input, windows={}),
                         capture=replace(config.capture, windows={"minimized_snapshot": True}))
        self.session = bridge.SilverCitySession(self.target, self.backend, legacy)
        self.addCleanup(self.session.close)

    def test_config_selects_shipping_client(self):
        config = plan_config()
        self.assertEqual(config.target.process_name, "SilverPalaceClient-Win64-Shipping.exe")
        self.assertFalse(config.target.visibility_recovery.enabled)
        self.assertFalse(config.capture.windows["minimized_snapshot"])
        with patch.object(bridge.SilverCityWindow, "create", side_effect=TargetRuntimeError("window_not_found", "missing")):
            with self.assertRaises(TargetRuntimeError) as error:
                bridge.SilverCityBridgeAdapter().open_session(config)
            self.assertEqual(error.exception.code, "window_not_found")

    def test_status_and_pixel(self):
        status = self.session.self_check()
        self.assertEqual(status["capture"]["frame_id"], "stream:4")
        self.assertFalse(status["input"]["ok"])
        self.assertFalse(any(status["capabilities"].values()))
        self.assertEqual(self.session.get_pixel_color_at(7, 12), (3, 7, 11))
        self.backend.capture.assert_called_with((7, 12, 1, 1))

    def test_no_input_or_activation(self):
        for operation, args in (("focus", ()), ("key_down", ("E",)), ("look_delta", (0, 1)), ("click", ())):
            with self.assertRaises(TargetRuntimeError) as error:
                getattr(self.session, operation)(*args)
            expected = "bridge_read_only" if operation == "key_down" else "input_capability_unsupported"
            self.assertEqual(error.exception.code, expected)
        self.session.release_all()
        self.target.focus.assert_not_called()

    def test_foreground_pointer_probe_and_hit_stay_on_the_bound_window(self):
        vp = bridge.virtual_pointer
        self.target.binding.pid = 42
        self.target.hwnd = 100
        self.target.is_foreground.return_value = True
        self.target.get_client_rect_screen.return_value = (10, 20, 320, 180)
        hit = dict(ok=True, command="pointer_hit", path_count=1,
                   client_x=7, client_y=12, screen_x=17, screen_y=32)
        mode = dict(ok=True, command="pointer_mode", active=True)
        frame = Mock(image_size=(320, 180), frame_id="one")
        with patch.object(vp.pointer_transport, "request", side_effect=[mode, hit]) as request, \
                patch.object(self.session, "_read_frame", return_value=frame):
            self.assertTrue(vp.probe_service(self.target)["ok"])
            result = self.session.pointer(vp.PointerGesture("hit", 7, 12))
            self.assertTrue(result["hit"])
            self.assertEqual([c.args[0] for c in request.call_args_list], [42, 42])
            self.target.is_minimized.return_value = True
            self.assertFalse(vp.probe_service(self.target)["ok"])
            with self.assertRaises(TargetRuntimeError):
                self.session.pointer(vp.PointerGesture("click", 7, 12))
            self.assertEqual(request.call_count, 2)
        self.target.focus.assert_not_called()

    def test_stale(self):
        self.frame.captured_at_monotonic -= 1
        with self.assertRaises(TargetRuntimeError) as error:
            self.session.self_check()
        self.assertEqual(error.exception.code, "bridge_frame_stale")
        self.assertEqual(self.backend.capture.call_count, 2)

    def test_expired_first_frame_is_discarded(self):
        expired = replace(self.frame, captured_at_monotonic=monotonic() - 1, frame_id="stream:3")
        self.backend.capture.side_effect = [expired, self.frame]
        self.assertEqual(self.session.capture().frame_id, "stream:4")

    def test_resize(self):
        self.target.get_client_rect.return_value = (0, 0, 640, 360)
        with self.assertRaises(TargetRuntimeError) as error:
            self.session.capture()
        self.assertEqual(error.exception.code, "bridge_viewport_changed")

    def test_lost_window(self):
        self.target.ensure_available.side_effect = TargetRuntimeError("window_target_lost", "lost")
        with self.assertRaises(TargetRuntimeError) as error:
            self.session.capture()
        self.assertEqual(error.exception.code, "window_target_lost")
        self.backend.capture.assert_not_called()

    def test_shutdown(self):
        self.session.close()
        self.session.close()
        self.session.release_all()
        self.backend.close.assert_called_once()
        with self.assertRaises(TargetRuntimeError) as error:
            self.session.capture()
        self.assertEqual(error.exception.code, "bridge_closed")

    def test_minimized_discards_preview_and_reports_client_size(self):
        self.target.is_minimized.return_value = True
        self.backend.capture.side_effect = [self.frame, self.frame, replace(self.frame, frame_id="stream:5")]
        with patch.object(bridge, "sleep"):
            frame = self.session.capture()
        self.assertEqual(frame.frame_id, "stream:5")
        self.assertEqual(frame.quality_flags, ["offscreen_snapshot"])
        self.backend.reset_after_target_recovery.assert_called_once()
        self.assertEqual(self.session.get_client_rect(), self.frame.window_rect)
        self.target.render_offscreen.assert_called_once()

    def test_minimized_stalled_stream_is_not_a_screenshot(self):
        self.target.is_minimized.return_value = True
        with patch.object(bridge, "sleep"), patch.object(bridge, "monotonic", side_effect=[
            self.frame.captured_at_monotonic, 1, self.frame.captured_at_monotonic, 3,
        ]):
            with self.assertRaises(TargetRuntimeError) as error:
                self.session.capture()
        self.assertEqual(error.exception.code, "bridge_frame_stalled")

    def test_stream_restart_discards_another_preview(self):
        self.target.is_minimized.return_value = True
        self.backend.capture.side_effect = [
            self.frame, replace(self.frame, frame_id="new:1"), replace(self.frame, frame_id="new:2")
        ]
        with patch.object(bridge, "sleep"):
            self.assertEqual(self.session.capture().frame_id, "new:2")

    def test_disabled_snapshot_never_restores(self):
        self.target.is_minimized.return_value = True
        self.session._minimized_snapshot = False
        with self.assertRaises(TargetRuntimeError) as error:
            self.session.capture()
        self.assertEqual(error.exception.code, "window_not_visible")
        self.target.render_offscreen.assert_not_called()

    def test_cancelled_hold_pairs_key_messages(self):
        with patch.object(keys.BackgroundKeyboard, "_ensure_integrity_compatible"), \
                patch.object(keys.win32gui, "PostMessage") as post, \
                patch.object(keys, "sleep", side_effect=InterruptedError):
            keyboard = keys.BackgroundKeyboard(self.target, 100, 40)
            with self.assertRaises(InterruptedError):
                keyboard.press_key("E")
            keyboard.key_up("E")
        self.assertEqual([call.args[1] for call in post.call_args_list], [256, 257])

    def test_no_pointer_even_when_keyboard_available(self):
        with patch.object(keys.BackgroundKeyboard, "_ensure_integrity_compatible"), \
                patch.object(keys.win32gui, "PostMessage") as post:
            config = plan_config()
            config.input.windows["accessible_buttons"] = False
            session = bridge.SilverCitySession(self.target, self.backend, config)
            self.addCleanup(session.close)
            self.assertFalse(session.capabilities()["absolute_pointer"])
            self.assertTrue(session.capabilities()["keyboard"])
            for op in (session.click, session.move_to, session.look_delta, session.move_relative):
                with self.assertRaises(TargetRuntimeError):
                    op(442, 42)
            post.assert_not_called()
        self.target.focus.assert_not_called()
        self.target.render_offscreen.assert_not_called()

    def test_button_is_independent_of_ordinary_pointer(self):
        with patch.object(bridge, "BackgroundKeyboard"), patch.object(bridge, "invoke_button") as invoke:
            self.enterContext(patch.object(bridge, "probe_buttons", return_value={"ok": True}))
            session = bridge.SilverCitySession(self.target, self.backend, plan_config())
            self.addCleanup(session.close)
            caps = session.capabilities()
            self.assertFalse(caps["absolute_pointer"])
            self.assertTrue(caps["accessible_button"])
            session.click(1238, 220)
            for request in ({"button": "right"}, {"clicks": 2}, {"button": "middle"}):
                with self.assertRaises(TargetRuntimeError):
                    session.click(1238, 220, **request)
            with self.assertRaises(TargetRuntimeError):
                session.click()
            invoke.assert_called_once_with(self.target, 1238, 220, poco_guard=False)
            self.target.render_offscreen.assert_not_called()

    def test_keyboard_does_not_restore_or_capture(self):
        self.target.is_minimized.return_value = True
        self.target.hwnd = 123
        with patch.object(keys.BackgroundKeyboard, "_ensure_integrity_compatible"), \
                patch.object(keys.win32gui, "PostMessage") as post, patch.object(keys, "sleep"):
            session = bridge.SilverCitySession(self.target, self.backend, plan_config())
            session.press_key("Q")
            session.key_down("E")
            session.close()
            session.close()
        self.assertEqual([call.args[:3] for call in post.call_args_list], [
            (123, 256, 81), (123, 257, 81), (123, 256, 69), (123, 257, 69),
        ])
        down, up = [call.args[3] for call in post.call_args_list[:2]]
        self.assertEqual((down ^ up) & 0xffffffff, 0xc0000000)
        self.target.render_offscreen.assert_not_called()
        self.target.focus.assert_not_called()
        self.backend.capture.assert_not_called()

    def test_integrity_mismatch_preserves_visible_capture(self):
        exc = TargetRuntimeError("input_integrity_mismatch", "insufficient rights")
        with patch.object(bridge, "BackgroundKeyboard", side_effect=exc):
            session = bridge.SilverCitySession(self.target, self.backend, plan_config())
        self.addCleanup(session.close)
        status = session.self_check()
        self.assertTrue(status["ok"])
        self.assertFalse(status["capabilities"]["keyboard"])
        self.assertEqual(status["input"]["code"], exc.code)
        with self.assertRaises(TargetRuntimeError):
            session.press_key("Q")


def no_desktop_input():
    stack = ExitStack()
    for module, names in (
        (window.win32gui, ("SetForegroundWindow", "SetWindowPos", "BringWindowToTop", "ShowWindow",
                          "SetFocus", "SetActiveWindow", "GetCursorPos")),
        (window.win32api, ("SetCursorPos", "GetCursorPos", "mouse_event", "keybd_event")),
    ):
        for name in names:
            stack.enter_context(patch.object(module, name, side_effect=AssertionError(name)))
    return stack


class AccessibleButtonTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(no_desktop_input())
        self.target = Mock(hwnd=111)
        self.target.get_client_rect.return_value = (0, 0, 1280, 720)
        self.target.get_client_rect_screen.return_value = (320, 156, 1280, 720)
        self.control = Mock()
        self.control.accRole = {0: 43}
        self.control.accDefaultAction = {0: "Press"}
        self.control.accState = {0: 0}
        self.control.accLocation.return_value = (1534, 352, 48, 48)
        self.enterContext(patch.object(buttons, "_provider", return_value=("api", None, None)))
        self.enterContext(patch.object(buttons, "sleep"))
        self.enterContext(patch.object(buttons, "_get_client", return_value="client"))
        self.viewport = buttons._viewport(self.target)
        self.hit_impl = buttons._hit_test
        self.hit = self.enterContext(patch.object(buttons, "_hit_test", return_value=(self.control, 0)))

    def test_invoke_single_target(self):
        buttons._invoke(self.target, self.viewport, 1238, 220)
        self.hit.assert_called_once_with("api", "client", 1558, 376)
        self.control.accDoDefaultAction.assert_called_once_with(0)

    def test_msaa_root_is_never_a_button(self):
        client = Mock()
        client.accHitTest.side_effect = [0, None, 7]
        for _ in range(2):
            self.assertIsNone(self.hit_impl(None, client, 100, 120))
        self.assertEqual(self.hit_impl(None, client, 100, 120), (client, 7))
        client.accDoDefaultAction.assert_not_called()

    def test_scaled_desktop_coordinates_and_negative_origin(self):
        geom = (0, 0, 1280, 720), (-1920, 10, 1920, 1080)
        self.assertEqual(buttons._screen_point(geom, 640, 360), (-960, 550))

    def test_invalid_point_does_not_query_provider(self):
        for x, y in ((-1, 15), (1280, 2), (20, 720), (None, 0)):
            with self.assertRaises(TargetRuntimeError):
                buttons._invoke(self.target, self.viewport, x, y)
        self.hit.assert_not_called()

    def test_non_button_or_unavailable(self):
        for role, state, action in ((42, 0, "Press"), (43, 1, "Press"), (43, 0x8000, "Press"),
                                     (43, 0x10000, "Press"), (43, 0, "")):
            self.control.accRole[0] = role
            self.control.accState[0] = state
            self.control.accDefaultAction[0] = action
            with self.assertRaises(TargetRuntimeError):
                buttons._invoke(self.target, self.viewport, 1238, 220)
        self.control.accDoDefaultAction.assert_not_called()

    def test_window_moves(self):
        self.target.get_client_rect_screen.side_effect = [(320, 156, 1280, 720), (330, 156, 1280, 720)]
        with self.assertRaises(TargetRuntimeError) as error:
            buttons._invoke(self.target, self.viewport, 1238, 220)
        self.assertEqual(error.exception.code, "bridge_viewport_changed")
        self.control.accDoDefaultAction.assert_not_called()

    def test_button_moves(self):
        self.control.accLocation.return_value = (1534, 420, 48, 48)
        with self.assertRaises(TargetRuntimeError) as error:
            buttons._invoke(self.target, self.viewport, 1238, 220)
        self.assertEqual(error.exception.code, "bridge_button_moved")
        self.control.accDoDefaultAction.assert_not_called()

    def test_same_client_polled_without_repeating_action(self):
        self.hit.side_effect = [None, None, (self.control, 0)]
        buttons._invoke(self.target, self.viewport, 1238, 220)
        self.assertEqual(self.hit.call_count, 3)
        self.assertTrue(all(c.args == ("api", "client", 1558, 376) for c in self.hit.call_args_list))
        self.control.accDoDefaultAction.assert_called_once_with(0)

    def test_no_widget_fails_closed(self):
        self.hit.return_value = None
        with self.assertRaises(TargetRuntimeError) as error:
            buttons._invoke(self.target, self.viewport, 1238, 220)
        self.assertEqual(error.exception.code, "bridge_button_not_found")
        self.control.accDoDefaultAction.assert_not_called()

    def test_underlying_login_button_and_clipped_controls_are_rejected(self):
        for box in ((320, 156, 1279, 720), (1534, 352, 80, 48)):
            self.control.accLocation.return_value = box
            with self.assertRaises(TargetRuntimeError) as error:
                buttons._invoke(self.target, self.viewport, 1238, 220)
            self.assertEqual(error.exception.code, "bridge_button_ambiguous")
        self.control.accDoDefaultAction.assert_not_called()

    def test_uncertain_invocation_not_repeated(self):
        self.control.accDoDefaultAction.side_effect = OSError("RPC disconnected")
        with self.assertRaises(TargetRuntimeError) as error:
            buttons._invoke(self.target, self.viewport, 1238, 220)
        self.assertEqual(error.exception.code, "input_result_unknown")
        self.control.accDoDefaultAction.assert_called_once_with(0)


class PlacementTests(unittest.TestCase):
    def test_minimized_state_operations_need_a_live_binding_but_no_viewport(self):
        target = window.SilverCityWindow(plan_config().target, Mock(hwnd=42, pid=7))
        with no_desktop_input(), patch.object(window.win32gui, "IsIconic", return_value=True), \
                patch.object(window.win32gui, "IsWindowVisible", return_value=True), \
                patch.object(target, "ensure_alive") as alive, patch.object(target, "get_client_rect_screen") as rect:
            result = target.ensure_available()
            self.assertFalse(result.attempted)
            alive.assert_called_once()
            rect.assert_not_called()
            alive.side_effect = TargetRuntimeError("window_target_lost", "rebound")
            with self.assertRaisesRegex(TargetRuntimeError, "rebound"):
                target.ensure_available()

    def test_capture_failure_restores_while_minimized(self):
        target = window.SilverCityWindow(Mock(), Mock(hwnd=42))
        old = (0, 2, (-32000, -32000), (-1, -1), (54, 39, 1350, 798))
        changes = []

        def place(hwnd, placement):
            self.assertEqual(hwnd, 42)
            changes.append(placement)

        with patch.object(window, "win32gui") as gui, patch.object(window, "win32api") as api, \
                patch.object(target, "ensure_alive"), patch.object(target, "ensure_valid"):
            api.EnumDisplayMonitors.return_value = [(1, None, (0, 0, 1920, 1080))]
            api.GetMonitorInfo.return_value = {"Monitor": (0, 0, 1920, 1080), "Work": (0, 0, 1920, 1040)}
            gui.GetForegroundWindow.return_value = 3
            gui.GetWindowPlacement.side_effect = lambda _: changes[-1] if changes else old
            gui.SetWindowPlacement.side_effect = place
            gui.IsIconic.side_effect = lambda _: not changes or changes[-1][1] == 7
            gui.GetWindowRect.side_effect = lambda _: changes[-1][4]
            with self.assertRaisesRegex(ValueError, "capture error"):
                with target.render_offscreen():
                    raise ValueError("capture error")
        self.assertEqual([p[1] for p in changes], [7, 4, 7, 7])
        self.assertEqual(changes[1][4][2], 0)
        self.assertEqual(changes[-1][4], old[4])
        gui.SetWindowPos.assert_not_called()
        gui.SetForegroundWindow.assert_not_called()
        api.SetCursorPos.assert_not_called()
        api.GetCursorPos.assert_not_called()
