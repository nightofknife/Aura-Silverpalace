"""Deterministic camera dynamics and Silver City task/transport contracts."""
import asyncio
import math
import random
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
import yaml

from packages.aura_core.scheduler.operation_scope import OperationScope
from packages.aura_core.scheduler.run_control import RunControl
from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.camera_actions import background_camera
from plans.silver_city.src.services import background_camera as camera
from plans.silver_city.src.services.drive_look import LEGACY_PROFILE, PROFILE, look_profile, recording_gain
from plans.silver_city.src.services import camera_hud
from plans.silver_city.src.services.camera_controller import CameraController, Pose, Turn, wrap


PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"


class SimCamera:
    """A lagged angular response with independent gains and no real-time waits."""
    def __init__(self, yaw=0., pitch=0., *, gain=.75, lag=.045, fps=60, seed=0):
        self.time = 0.
        self.yaw = self.wanted_yaw = yaw
        self.pitch = self.wanted_pitch = pitch
        self.gain = gain
        self.lag = lag
        self.period = 1 / fps
        self.position = (10., 20., 30.)
        self.inputs = []
        self.stops = 0
        self.interrupt_at = None
        self.random = random.Random(seed)
        self.controller = CameraController(self, clock=lambda: self.time)

    def check(self):
        if self.interrupt_at is not None and self.time >= self.interrupt_at:
            raise InterruptedError("User took over")

    def wait(self, seconds):
        self.time += seconds
        alpha = 1 - math.exp(-seconds / self.lag)
        self.yaw += (self.wanted_yaw - self.yaw) * alpha
        self.pitch += (self.wanted_pitch - self.pitch) * alpha

    def pose(self):
        self.wait(self.period)
        return Pose(self.pitch, wrap(self.yaw), self.position, 17.)

    def look(self, pitch, yaw):
        assert max(abs(pitch), abs(yaw)) <= 1
        self.wait(self.period)
        self.inputs.append((pitch, yaw))
        gain = self.gain * self.random.uniform(.86, 1.12)
        self.wanted_yaw += gain * yaw
        self.wanted_pitch = min(35., max(-70., self.wanted_pitch + gain * .53 * pitch))

    def stop(self):
        self.stops += 1
        self.inputs.append((0., 0.))


class FeedbackTests(unittest.TestCase):
    def test_absolute_shortest_route_in_both_directions(self):
        for sign in (1, -1):
            io = SimCamera(yaw=sign * 179, pitch=10)
            result = io.controller.turn(Turn("absolute", yaw=-sign * 179, tolerance=.1))
            self.assertAlmostEqual(result["delta_yaw"], sign * 2, delta=.1)
            self.assertEqual(result["delta_pitch"], 0)
            self.assertTrue(result["verified"])
            self.assertEqual(io.inputs[-1], (0, 0))

    def test_relative_across_seam_and_revolution(self):
        for yaw in (-270, 180, -180, 360):
            io = SimCamera(yaw=161)
            result = io.controller.turn(Turn(yaw=yaw, timeout_ms=25000))
            self.assertAlmostEqual(result["delta_yaw"], yaw, delta=.35)

    def test_uncertain_gain_and_lag(self):
        for i in range(60):
            rng = random.Random(i)
            io = SimCamera(yaw=rng.uniform(-180, 180), pitch=-8, gain=rng.uniform(.32, 1.1),
                           lag=rng.uniform(.018, .07), fps=rng.randint(35, 100), seed=i)
            yaw, pitch = rng.uniform(-110, 110), rng.uniform(-20, 20)
            with self.subTest(case=i):
                result = io.controller.turn(Turn(yaw=yaw, pitch=pitch, tolerance=.3, timeout_ms=20000))
                self.assertAlmostEqual(result["delta_yaw"], yaw, delta=.3)
                self.assertAlmostEqual(result["delta_pitch"], pitch, delta=.3)
                self.assertLessEqual(result["drift_deg"], .08)
                io.wait(.5)
                self.assertAlmostEqual(wrap(io.yaw - result["target_yaw"]), 0, delta=.35)
                self.assertAlmostEqual(io.pitch, result["target_pitch"], delta=.35)

    def test_point_bearing_uses_actor_xy_not_character_rotation(self):
        for x, y, expected in [(110, 20, 0), (10, 120, 90), (10, -80, -90), (-90, 120, 135)]:
            io = SimCamera(yaw=-5, pitch=-10)
            result = io.controller.turn(Turn("point", x=x, y=y))
            self.assertAlmostEqual(result["after"]["yaw"], expected, delta=.35)
            self.assertEqual(result["after"]["pitch"], -10)
            self.assertEqual(result["character_displacement_cm"], 0)

    def test_point_recomputes_bearing_when_actor_moves(self):
        io = SimCamera(yaw=-55, pitch=-10)
        read_pose = io.pose

        def walking():
            io.position = (10., 20. + min(100., 120 * io.time), 30.)
            return read_pose()

        io.pose = walking
        result = io.controller.turn(Turn("point", x=510, y=520))
        self.assertEqual(result["character_displacement_cm"], 100)
        self.assertAlmostEqual(result["target_yaw"], math.degrees(math.atan2(400, 500)))
        self.assertAlmostEqual(result["target_yaw"], result["after"]["yaw"], delta=.35)

    def test_slow_and_fast_responses_settle_after_the_final_sample(self):
        # The very slowest simulated input can require the entire time
        # budget for a half-turn. A timeout must not be reported as success.
        for i in range(1200):
            rng = random.Random(3241 + i)
            lag = rng.choice([.025, .05, .075, .1])
            gain = rng.choice([.2, .375, .75, 1., 1.25, 1.5])
            fps = rng.choice([30, 60, 100])
            y0, p0 = rng.uniform(-180, 180), rng.uniform(-25, 5)
            yaw, pitch = rng.uniform(-175, 175), rng.uniform(-23, 19)
            io = SimCamera(yaw=y0, pitch=p0, gain=gain, fps=fps, lag=lag, seed=i)
            with self.subTest(case=i, gain=gain, fps=fps, yaw=yaw):
                try:
                    result = io.controller.turn(Turn(yaw=yaw, pitch=pitch, timeout_ms=30000))
                except TargetRuntimeError as exc:
                    self.assertEqual(exc.code, "camera_timeout")
                    self.assertGreater(abs(yaw) / (fps * gain), 25)
                    self.assertGreaterEqual(io.time, 30)
                    self.assertEqual(io.inputs[-1], (0, 0))
                    continue
                io.wait(.5)
                self.assertAlmostEqual(io.yaw, y0 + yaw, delta=.35)
                self.assertAlmostEqual(io.pitch, p0 + pitch, delta=.35)
                self.assertTrue(result["verified"])

    def test_stall_and_limit_release_axes(self):
        for io, request in ((SimCamera(gain=0), Turn(yaw=90)), (SimCamera(pitch=34), Turn(pitch=12))):
            with self.assertRaises(TargetRuntimeError) as exc:
                io.controller.turn(request)
            self.assertEqual(exc.exception.code, "camera_stalled")
            self.assertEqual(io.inputs[-1], (0, 0))
            self.assertLess(io.time, 3)

    def test_cancel_timeout_pose_loss_and_uncertain_dispatch_release(self):
        for scenario in ("cancel", "timeout", "pose", "input"):
            io = SimCamera()
            if scenario == "cancel":
                io.interrupt_at = .1
            if scenario == "pose":
                io.pose = Mock(side_effect=[io.pose(), RuntimeError("Lost pose")])
            if scenario == "input":
                io.look = Mock(side_effect=RuntimeError("Missing acknowledgement"))
            with self.subTest(case=scenario), self.assertRaises((RuntimeError, InterruptedError)):
                io.controller.turn(Turn(yaw=175, timeout_ms=500))
            self.assertEqual(io.stops, 1)
            self.assertEqual(io.inputs[-1], (0, 0))
            if scenario == "input":
                io.look.assert_called_once()

    def test_already_there_and_invalid_request_do_not_send(self):
        io = SimCamera()
        result = io.controller.turn(Turn(yaw=.05))
        self.assertEqual(result["commands"], 0)
        self.assertFalse(io.inputs)
        for request in (Turn("point", x=10, y=20), Turn(pitch=120)):
            with self.assertRaises(TargetRuntimeError):
                SimCamera().controller.turn(request)
        for params in ({}, {"yaw": True}, {"pitch": float("nan")}, {"mode": "point", "yaw": 5},
                       {"yaw": 20, "x": 5}, {"yaw": 361}, {"yaw": 5, "timeout_ms": True},
                       {"yaw": 5, "tolerance": 0}, {"mode": "invalid", "yaw": 0}):
            with self.subTest(params=params), self.assertRaises(TargetRuntimeError):
                Turn(**params)

    def test_hold_has_bounded_ticks_and_observed_rotation(self):
        io = SimCamera(fps=120)
        result = io.controller.hold(.5, -.7, duration_ms=200, tick_ms=20)
        self.assertLess(result["delta_yaw"], 0)
        self.assertGreater(result["delta_pitch"], 0)
        self.assertLessEqual(result["commands"], 11)
        self.assertEqual(io.inputs[-1], (0, 0))

    def test_stalled_long_hold_stops_early_including_slow_ticks(self):
        for tick in (16, 500, 1000):
            io = SimCamera(gain=0)
            with self.subTest(tick=tick), self.assertRaises(TargetRuntimeError) as exc:
                io.controller.hold(-.4, .6, duration_ms=30000, tick_ms=tick)
            self.assertEqual(exc.exception.code, "camera_stalled")
            self.assertLess(io.time, 2)
            self.assertEqual(io.inputs[-1], (0, 0))


class ContinuousLookTests(unittest.TestCase):
    def test_normalized_rate_keeps_axes_in_range_across_frequencies(self):
        for hz in range(10, 61):
            p = look_profile(hz)
            self.assertTrue(1 <= p["calls"] <= 31)
            self.assertTrue(0 < p["scale"] <= 1)
            equivalent = (p["calls"] + 1) * 0.5 * p["scale"]
            self.assertAlmostEqual(equivalent * 0.75 * hz, 120)
            self.assertAlmostEqual(equivalent * 0.40 * hz, 64)
            self.assertEqual(recording_gain({"hz": hz, "look_response": p}), p["gain"])
            old = look_profile(hz, LEGACY_PROFILE)
            self.assertEqual(recording_gain({"hz": hz, "look_response": old}), 80 / hz)
        self.assertEqual(recording_gain({"hz": 20}), 1)
        self.assertEqual(look_profile(20), dict(profile="pc_look_rate.v2", calls=15, scale=1., gain=8.))
        original = dict(profile="pc_look_rate.v1", calls=7, scale=1., gain=4.)
        self.assertEqual(recording_gain({"hz": 20, "look_response": original}), 4)
        for wrong in (original | dict(profile=PROFILE), original | dict(scale=True),
                      original | dict(calls=7.), original | dict(profile="pc_look_rate.v3"), {}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                recording_gain({"hz": 20, "look_response": wrong})
        with self.assertRaises(ValueError):
            recording_gain({"hz": 20, "look_response": look_profile(10)})

    def test_one_request_per_decision_and_independent_zero(self):
        with patch.object(camera.bridge_io, "exchange") as send:
            send.return_value = {"ok": True, "result": "look_applied"}
            camera._drive_look(51, 0.01, -1, hz=20)
            send.assert_called_once()
            data = send.call_args.args[1]
            self.assertIn(b"for i = 1, 15 do", data)
            self.assertIn(b"SimulateLookInput(0.01000000, -1.00000000, false)", data)
            self.assertEqual(data.count(b"\n"), 1)
            self.assertTrue(send.call_args.kwargs["mutating"])
            send.return_value = {"ok": True, "command": "look"}
            camera._drive_look(51, 0, 0, hz=20)
            self.assertEqual(send.call_args.args[1], b"LOOK 0.00000000 0.00000000 0 800\n")
            self.assertEqual(send.call_count, 2)

    def test_reject_invalid_values_and_never_repeat_an_uncertain_turn(self):
        with patch.object(camera.bridge_io, "exchange") as send:
            for value in (-1.01, 1.01, math.nan, math.inf, True, "1", 0.001, -0.055):
                with self.subTest(value=value), self.assertRaises(TargetRuntimeError):
                    camera._drive_look(51, value, 0, hz=20)
            send.assert_not_called()
            send.return_value = {"ok": True, "result": "unavailable"}
            with self.assertRaises(TargetRuntimeError) as err:
                camera._drive_look(51, 0, 1, hz=20)
            self.assertEqual(err.exception.code, "input_result_unknown")
            send.assert_called_once()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.target = self.session.target
        self.target.binding.pid = 1234
        self.target.hwnd = 42
        self.target.is_minimized.return_value = False
        self.target.get_client_rect_screen.return_value = (10, 20, 1280, 720)
        self.target.get_client_rect.return_value = (0, 0, 1280, 720)
        self.session._read_frame.return_value = SimpleNamespace(frame_id="1:1", image_size=(1280, 720), image=None)
        self.fg = self.enterContext(patch.object(camera.win32gui, "GetForegroundWindow", return_value=65))
        self.enterContext(patch.object(camera.win32process, "GetWindowThreadProcessId", return_value=(33, 11)))
        self.alt = self.enterContext(patch.object(camera.win32api, "GetAsyncKeyState", return_value=0))
        self.hud = self.enterContext(patch.object(camera, "world_hud", return_value="compact"))
        self.link = self.enterContext(patch.object(camera.bridge_io, "exchange"))
        self.link.return_value = {"ok": True, "pid": 1234, "generation": 2,
                                  "payload": {"id": "silver_city", "capabilities": 7}}

    def test_only_verified_open_hud_gets_a_paired_alt_tap(self):
        self.hud.side_effect = ["expanded", "compact"]
        io = camera.BackgroundCamera(self.session)
        self.assertTrue(io.alt_released)
        self.session.press_key.assert_called_once_with("alt")
        self.assertEqual(self.link.call_count, 1)

    def test_never_interfere_with_user_alt_or_unrecognized_page(self):
        for stage, held, auto in (("expanded", 0x8000, True), ("expanded", 0, False), ("unknown", 0, True)):
            self.hud.return_value = stage
            self.alt.return_value = held
            with self.assertRaises(TargetRuntimeError):
                camera.BackgroundCamera(self.session, auto_release_alt=auto)
        self.session.press_key.assert_not_called()

    def test_foreground_minimized_and_switched_service(self):
        self.fg.return_value = 42
        with self.assertRaises(TargetRuntimeError):
            camera.BackgroundCamera(self.session)
        self.fg.return_value = 65
        self.target.is_minimized.return_value = True
        with self.assertRaises(TargetRuntimeError):
            camera.BackgroundCamera(self.session)
        self.link.assert_not_called()
        self.target.is_minimized.return_value = False
        io = camera.BackgroundCamera(self.session)
        self.link.return_value["generation"] = 3
        with self.assertRaises(TargetRuntimeError) as failure:
            io.check_state()
        self.assertEqual(failure.exception.code, "camera_service_changed")

    def test_input_and_cleanup_never_clear_movement(self):
        io = camera.BackgroundCamera(self.session)
        self.link.reset_mock()
        self.link.return_value = {"ok": True, "command": "look"}
        io.look(-.3, .65)
        self.fg.return_value = 42
        with self.assertRaises(TargetRuntimeError):
            io.check()
        io.stop()
        self.assertEqual([c.args[1] for c in self.link.call_args_list], [
            b"LOOK -0.30000000 0.65000000 0 800\n", b"LOOK 0.00000000 0.00000000 0 800\n"])
        self.target.focus.assert_not_called()

    def test_drive_can_recheck_only_an_empty_foreground_handle(self):
        self.fg.side_effect = [0, None, 65]
        cancel = Mock()
        with patch.object(camera, "sleep"), patch.object(camera, "monotonic", return_value=0):
            self.assertEqual(camera._background(self.target, check_cancel=cancel), 1234)
        self.assertEqual(cancel.call_count, 2)
        self.link.assert_not_called()
        self.target.focus.assert_not_called()

    def test_unknown_focus_never_uses_a_cached_window(self):
        self.fg.return_value = 0
        with self.assertRaises(TargetRuntimeError):
            camera._background(self.target)
        with patch.object(camera, "sleep"), patch.object(camera, "monotonic", side_effect=[0, 0, .041]):
            with self.assertRaises(TargetRuntimeError) as exc:
                camera._background(self.target, check_cancel=Mock())
        self.assertEqual(exc.exception.code, "bridge_foreground_conflict")
        self.link.assert_not_called()

    def test_transfer_to_game_or_esc_during_focus_check_aborts(self):
        with patch.object(camera, "sleep"), patch.object(camera, "monotonic", return_value=0):
            for handles in ([42, 65], [None, 42, 65]):
                self.fg.side_effect = handles
                with self.assertRaises(TargetRuntimeError) as exc:
                    camera._background(self.target, check_cancel=Mock())
                self.assertEqual(exc.exception.code, "bridge_foreground_conflict")
            self.fg.side_effect = [None, 65]
            stop = Mock(side_effect=TargetRuntimeError("movement_interrupted", "Esc"))
            with self.assertRaises(TargetRuntimeError) as exc:
                camera._background(self.target, check_cancel=stop)
            self.assertEqual(exc.exception.code, "movement_interrupted")
        self.link.assert_not_called()

    def test_focus_retry_does_not_survive_minimizing_the_window(self):
        self.fg.side_effect = [None, 65]
        self.target.is_minimized.side_effect = [False, True]
        with patch.object(camera, "sleep"), patch.object(camera, "monotonic", return_value=0):
            with self.assertRaises(TargetRuntimeError):
                camera._background(self.target, check_cancel=Mock())
        self.link.assert_not_called()

    def test_stop_on_foreground_change_during_hud_read(self):
        io = camera.BackgroundCamera(self.session)
        self.hud.side_effect = lambda _: setattr(self.fg, "return_value", 42) or "compact"
        io.next_screen_check = 0
        with self.assertRaises(TargetRuntimeError) as exc:
            io.check()
        self.assertEqual(exc.exception.code, "bridge_foreground_conflict")
        self.assertTrue(all(c.args[1] == b"STATUS\n" for c in self.link.call_args_list))

    def test_pause_between_commands_aborts_even_after_immediate_resume(self):
        async def run():
            control = RunControl("camera-pause-test")
            with control.context(), OperationScope().activate():
                io = camera.BackgroundCamera(self.session)
                io.pose = Mock(return_value=Pose(0, 0, (0, 0, 0), 0))
                self.link.reset_mock()

                def reply(pid, payload, **kwargs):
                    if self.link.call_count == 1:
                        control.pause("paused")
                        control.resume()
                    return {"ok": True, "command": "look"}

                self.link.side_effect = reply
                with self.assertRaises(TargetRuntimeError) as exc:
                    io.execute(Turn(yaw=30))
                self.assertEqual(exc.exception.code, "camera_interrupted")
                self.assertEqual([c.args[1] for c in self.link.call_args_list], [
                    b"LOOK 0.00000000 1.00000000 0 800\n", b"LOOK 0.00000000 0.00000000 0 800\n"])

        asyncio.run(run())

    def test_missing_pose_invalid_receipt_and_rebound_cleanup(self):
        io = camera.BackgroundCamera(self.session)
        io.info.pose = Mock(return_value={"ok": True, "target_pid": 1234})
        with self.assertRaises(TargetRuntimeError) as exc:
            io.pose()
        self.assertEqual(exc.exception.code, "camera_pose_invalid")
        self.link.reset_mock()
        self.link.return_value = {"ok": True, "command": "move"}
        with self.assertRaises(TargetRuntimeError) as exc:
            io.look(0., .8)
        self.assertEqual(exc.exception.code, "input_result_unknown")
        self.target.binding.pid = 5678
        with self.assertRaises(TargetRuntimeError) as exc:
            io.stop()
        self.assertEqual(exc.exception.code, "camera_stop_unknown")
        self.link.assert_called_once()

    def test_cli_input_contract(self):
        task = yaml.safe_load((PLAN/"tasks/background_camera.yaml").read_text(encoding="utf8"))
        config = yaml.safe_load((PLAN/"config.yaml").read_text(encoding="utf8"))
        ok, values = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], {"yaw": -20.5})
        self.assertTrue(ok, values)
        adapter = Mock()
        adapter.open_session.return_value = self.session
        background_camera(adapter, config, **values)
        self.session.turn_camera.assert_called_once_with(Turn(yaw=-20.5), auto_release_alt=True)
        self.session.close.assert_called_once()


class HudTests(unittest.TestCase):
    def test_world_requires_both_anchors(self):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)

        def put(name):
            right, y, w, rows = camera_hud._HINTS[name]
            x = 1280 - right
            image[y:y + len(rows), x:x + w] = camera_hud._glyph(name)[:, :, None] * 220

        put("alt")
        self.assertEqual(camera_hud.world_hud(image), "unknown")
        put("tab")
        self.assertEqual(camera_hud.world_hud(image), "compact")
        self.assertEqual(camera_hud.world_hud(cv2.resize(image, (1920, 1080))), "compact")
        put("esc")
        self.assertEqual(camera_hud.world_hud(image), "unknown")
        put("f1")
        self.assertEqual(camera_hud.world_hud(image), "expanded")
