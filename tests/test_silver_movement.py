"""Motion and gait tests with a virtual clock and an isolated Windows stop event."""
import math
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import win32con
import win32event
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.movement_actions import background_movement
from plans.silver_city.src.services import background_movement as world
from plans.silver_city.src.services import movement_transport as transport
from plans.silver_city.src.services import walk_mode
from plans.silver_city.src.services.background_keyboard import BackgroundKeyboard
from plans.silver_city.src.services.camera_controller import Pose, wrap
from plans.silver_city.src.services.movement_controller import Move, MovementController
from plans.silver_city.src.services.movement_samples import Sample, measure, stationary


PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"


class FakeAxes:
    def __init__(self, game):
        self.game = game
        self.started_at = self.stopped_at = None
        self.keys = ()
        self.messages = 0
        self.stop_failed = False
        self.stops = 0

    def start(self, right, forward, duration_ms, *, sprint):
        self.started_at = self.game.now
        self.until = self.started_at + duration_ms/1000
        self.vector = (forward, right)
        self.keys = transport.direction_keys(right, forward) + (("left_shift",) if sprint else ())

    def stop(self):
        if self.started_at is not None and self.stopped_at is None:
            self.stops += 1
            self.stopped_at = self.game.now
        if self.stop_failed:
            raise RuntimeError("no release receipt")


class SimGame:
    def __init__(self):
        self.now = 0.
        self.xy = [100., 200.]
        self.yaw, self.pitch = 177., -5.
        self.mode = "walk"
        self.jumped = None
        self.held = set()
        self.cancel_after = None
        self.ignore = set()
        self.axes = FakeAxes(self)
        self.look_stops = 0
        self.sprint_stops = 0
        self.gait_log = []

    def run(self, move, *, trace=False):
        return MovementController(self, clock=lambda: self.now).run(move, include_samples=trace)

    def wait(self, seconds):
        if self.axes.started_at is not None and self.axes.stopped_at is None:
            dt = min(seconds, max(0., self.axes.until - self.now))
            speed = 460 if self.mode == "run" else 100
            if "left_shift" in self.axes.keys and "sprint" not in self.ignore:
                speed = 700
                self.mode = "run"
            if "extra_speed" in self.ignore:
                speed = 690
            if "movement" in self.ignore:
                speed = 0
            f, r = self.axes.vector
            yaw = math.radians(self.yaw)
            self.xy[0] += speed*dt*(f*math.cos(yaw) - r*math.sin(yaw))
            self.xy[1] += speed*dt*(f*math.sin(yaw) + r*math.cos(yaw))
        self.now += seconds

    def check(self):
        if self.cancel_after is not None and self.axes.started_at is not None:
            if self.now - self.axes.started_at >= self.cancel_after:
                raise InterruptedError("pause")

    def pose(self):
        self.wait(.008)
        z = 10.
        if self.jumped is not None:
            elapsed = (self.now - self.jumped) / .8
            z += max(0., 160 * 4 * elapsed * (1-elapsed))
        return Pose(self.pitch, wrap(self.yaw), (*self.xy, z+96), 15., (*self.xy, z))

    def gait(self):
        return self.mode

    def set_gait(self, mode):
        self.gait_log.append(mode)
        self.mode = mode
        return mode

    def key_down(self, key):
        self.held.add(key)
        if key == "space" and "jump" not in self.ignore:
            self.jumped = self.now
            self.mode = "run"

    def key_up(self, key):
        self.held.remove(key)

    def look(self, pitch, yaw):
        self.wait(.016)
        self.yaw += yaw * .75
        self.pitch += pitch * .4

    def stop_look(self):
        self.look_stops += 1

    def release_sprint(self):
        self.sprint_stops += 1


class ControllerTests(unittest.TestCase):
    def test_eight_directions_relative_to_camera(self):
        for forward, right, keys in [
            (1, 0, "w"), (-1, 0, "s"), (0, -1, "a"), (0, 1, "d"),
            (1, -1, "wa"), (1, 1, "wd"), (-1, -1, "sa"), (-1, 1, "sd"),
        ]:
            with self.subTest(keys=keys):
                sim = SimGame()
                result = sim.run(Move(forward=forward, right=right))
                self.assertAlmostEqual(result["distance_xy_cm"], 50., delta=.01)
                self.assertAlmostEqual(wrap(result["relative_bearing"] - math.degrees(math.atan2(right, forward))),
                                       0., delta=.01)
                self.assertEqual(result["keys"], list(keys))
                self.assertTrue(result["stationary"] and result["verified"])
                self.assertEqual(sim.axes.stops, 1)
                self.assertNotIn("trace", result)

    def test_analog_and_diagonal_are_distinct(self):
        for f, r in ((.41, .12), (-.42, 0), (.8, -.8)):
            self.assertEqual(transport.direction_keys(*Move(forward=f, right=r).axes),
                             ("w", "a") if f == .8 else ())
        self.assertAlmostEqual(math.hypot(*Move(forward=1, right=.5).axes), 1)
        self.assertEqual(Move(forward=.25).axes, (0, .25))

    def test_standing_jump_and_natural_gait_change(self):
        sim = SimGame()
        result = sim.run(Move(jump=True), trace=True)
        self.assertTrue(result["jump_observed"])
        self.assertAlmostEqual(result["jump_rise_cm"], 160., delta=2)
        self.assertEqual(result["distance_xy_cm"], 0)
        self.assertIsNone(sim.axes.started_at)
        self.assertFalse(sim.held)
        self.assertEqual(sim.gait_log, ["walk"])
        self.assertEqual(result["trace"][-1]["feet_xyz_cm"][2], 10.)

    def test_hold_shift_jump_and_turn_in_one_transaction(self):
        sim = SimGame()
        result = sim.run(Move(forward=1, sprint=True, jump=True, yaw=24, pitch=3), trace=True)
        self.assertTrue(result["sprint_observed"] and result["jump_observed"])
        self.assertEqual(result["keys"], ["w", "left_shift", "space"])
        self.assertEqual(sim.gait_log, ["walk"])
        self.assertAlmostEqual(result["delta_yaw"], 24, delta=.35)
        self.assertAlmostEqual(result["delta_pitch"], 3, delta=.35)
        self.assertGreater(result["yaw_while_moving"], 20)
        self.assertGreater(result["along_cm"], 1020)
        self.assertGreater(sim.look_stops, 0)
        self.assertEqual(sim.sprint_stops, 1)
        self.assertEqual(sim.axes.stops, 1)
        self.assertFalse(sim.held)

    def test_keep_selected_gait(self):
        sim = SimGame()
        sim.run(Move(right=-1, gait="run", restore_gait=False))
        self.assertEqual(sim.mode, "run")
        self.assertEqual(sim.gait_log, ["run"])

    def test_sustained_unrequested_acceleration_is_not_a_normal_run(self):
        sim = SimGame()
        sim.ignore.add("extra_speed")
        with self.assertRaises(TargetRuntimeError) as exc:
            sim.run(Move(forward=-1, gait="run"))
        self.assertEqual(exc.exception.code, "movement_speed_unexpected")
        self.assertTrue(exc.exception.detail["sprint_observed"])
        self.assertFalse(exc.exception.detail["sprint_requested"])
        self.assertEqual(sim.sprint_stops, 0)

    def test_ignored_actions_are_not_verified(self):
        for ignored, move, code in [
                ("jump", Move(forward=1, jump=True), "movement_jump_unconfirmed"),
                ("sprint", Move(forward=1, sprint=True), "movement_sprint_unconfirmed"),
                ("movement", Move(forward=1), "movement_not_observed"),
                ("movement", Move(forward=1, duration_ms=4000), "movement_stalled")]:
            sim = SimGame()
            sim.ignore.add(ignored)
            with self.subTest(ignored=ignored), self.assertRaises(TargetRuntimeError) as exc:
                sim.run(move)
            self.assertEqual(exc.exception.code, code)
            self.assertEqual(sim.axes.stops, 1)
            self.assertFalse(sim.held)
            self.assertLess(sim.now, 3)

    def test_cancel_releases_owned_keys_axes_and_camera(self):
        sim = SimGame()
        sim.cancel_after = .18
        with self.assertRaises(InterruptedError):
            sim.run(Move(forward=1, yaw=90, jump=True, jump_at_ms=125))
        self.assertEqual(sim.axes.stops, 1)
        self.assertIsNotNone(sim.jumped)
        self.assertFalse(sim.held)
        self.assertEqual(sim.look_stops, 1)

    def test_neutral_failure_never_claims_success(self):
        sim = SimGame()
        sim.axes.stop_failed = True
        with self.assertRaises(TargetRuntimeError) as exc:
            sim.run(Move(forward=1))
        self.assertEqual(exc.exception.code, "movement_stop_unknown")

    def test_invalid_motion_rejected_before_input(self):
        for params in [{}, {"forward": True}, {"forward": -1.01}, {"right": float("nan")},
                       {"jump": 1}, {"sprint": True}, {"forward": 1, "gait": "typo"},
                       {"forward": 1, "jump_at_ms": 80}, {"forward": 1, "duration_ms": 5001},
                       {"right": 1, "jump": True, "jump_at_ms": -10},
                       {"forward": 1, "duration_ms": 200, "jump": True, "jump_at_ms": 190},
                       {"forward": 1, "gait": "walk", "sprint": True}, {"right": 1, "pitch": 92}]:
            with self.subTest(params=params), self.assertRaises(TargetRuntimeError):
                Move(**params)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.pid = os.getpid()
        self.target = SimpleNamespace(binding=SimpleNamespace(pid=self.pid), hwnd=521, ensure_alive=Mock())
        self.keyboard = BackgroundKeyboard.__new__(BackgroundKeyboard)
        self.keyboard._held_keys = set()
        self.keyboard._post = Mock()
        self.axes = transport.TimedMovement(self.target, self.pid, self.keyboard)
        self.addCleanup(self.axes.stop)

    def test_left_shift_and_two_keys_released_in_reverse_order_on_deadline(self):
        released = Event()
        self.keyboard._post.side_effect = lambda vk, down: released.set() if (vk, down) == (87, False) else None
        self.axes.start(*Move(right=1, forward=1).axes, 80, sprint=True)
        self.assertTrue(released.wait(1.5))
        self.axes.stop()
        self.assertEqual(self.keyboard._post.call_args_list, [
            call(87, True), call(68, True), call(win32con.VK_LSHIFT, True),
            call(win32con.VK_LSHIFT, False), call(68, False), call(87, False)])
        self.assertFalse(self.keyboard._held_keys)
        self.assertLess(self.axes.stopped_at - self.axes.started_at, .6)

    def test_no_checkpoint_does_not_leave_keys_held(self):
        up = Event()
        self.keyboard._post.side_effect = lambda vk, down: up.set() if not down else None
        self.axes.MAX_GAP = .055
        self.axes.start(0, -1, 5000)
        self.assertTrue(up.wait(1.5))
        with self.assertRaises(TargetRuntimeError) as exc:
            self.axes.check()
        self.assertEqual(exc.exception.code, "movement_watchdog")
        self.assertFalse(self.keyboard._held_keys)

    def test_continuous_hold_preserves_shared_keys_and_expires_without_renewal(self):
        with patch.object(transport, "monotonic", return_value=1.) as clock:
            self.axes.start(0, 1, 160)
            for i in range(1, 15):
                clock.return_value = 1 + i * .1
                self.assertTrue(self.axes.renew_direction(0, 1))
            self.assertTrue(self.axes.renew_direction(*Move(forward=1, right=1).axes))
            self.assertTrue(self.axes.renew_direction(1, 0))
            self.assertEqual(self.keyboard._post.call_args_list, [call(87, True), call(68, True), call(87, False)])
            clock.return_value += .17
            self.assertFalse(self.axes.renew_direction(1, 0))
            self.assertFalse(self.axes.renew_direction(0, 1))
            self.assertEqual(self.keyboard._post.call_args_list[-1], call(68, False))
            self.assertFalse(self.keyboard._held_keys)

    def test_failed_turn_releases_only_keys_owned_by_pursuit(self):
        self.keyboard.key_down("d")
        self.axes.start(0, 1, 500)
        with self.assertRaises(TargetRuntimeError):
            self.axes.renew_direction(*Move(forward=1, right=1).axes)
        self.assertEqual(self.keyboard._held_keys, {68})
        self.assertEqual(self.keyboard._post.call_args_list, [call(68, True), call(87, True), call(87, False)])

    def test_silent_stream_releases_a_renewed_direction_without_another_poll(self):
        up = Event()
        self.keyboard._post.side_effect = lambda vk, down: up.set() if not down else None
        self.axes.start(0, 1, 160)
        self.assertTrue(self.axes.renew_direction(0, 1))
        self.assertTrue(up.wait(1.5))
        self.assertFalse(self.axes.renew_direction(0, 1))
        self.assertEqual(self.keyboard._post.call_args_list, [call(87, True), call(87, False)])
        self.assertFalse(self.keyboard._held_keys)

    def test_failed_start_releases_only_our_keys(self):
        self.keyboard.key_down("d")
        with self.assertRaises(TargetRuntimeError):
            self.axes.start(*Move(forward=1, right=1).axes, 200)
        self.assertEqual(self.keyboard._held_keys, {68})
        self.assertEqual(self.keyboard._post.call_args_list, [call(68, True), call(87, True), call(87, False)])

    def test_analog_refresh_and_release_are_movement_only(self):
        def receipt(pid, line, **kwargs):
            cmd, r, f, layer, _ = line.decode().split()
            self.assertEqual((pid, cmd, layer), (self.pid, "MOVE", "1"))
            self.assertTrue(kwargs["mutating"])
            return dict(command="move", ok=True, applied=dict(override=True, right=float(r), forward=float(f)))

        with patch.object(transport.bridge_io, "exchange", side_effect=receipt) as wire:
            self.axes.start(.5, -.25, 500)
            self.axes._next = 0
            self.axes.refresh()
            self.axes.stop()
            self.axes.refresh()
            self.axes.stop()
        self.assertEqual([c.args[1] for c in wire.call_args_list], [
            b"MOVE 0.50000000 -0.25000000 1 500\n", b"MOVE 0.50000000 -0.25000000 1 500\n",
            b"MOVE 0.00000000 0.00000000 1 500\n"])
        self.keyboard._post.assert_not_called()

    def test_lost_first_receipt_never_replays_motion(self):
        with patch.object(transport.bridge_io, "exchange", side_effect=[
                {"command": "look", "ok": True},
                {"command": "move", "ok": True, "applied": {"override": True, "forward": 0, "right": 0}}]) as wire:
            with self.assertRaises(TargetRuntimeError) as exc:
                self.axes.start(.4, 0, 400)
            self.assertEqual(exc.exception.code, "input_result_unknown")
            self.assertEqual(wire.call_count, 2)
            self.assertEqual(wire.call_args.args[1], b"MOVE 0.00000000 0.00000000 1 500\n")

    def test_logical_shift_cleanup_is_a_release_only(self):
        receipt = {"ok": True, "command": "key_release", "key": "LK_Key_LeftShift", "released": True}
        with patch.object(transport.bridge_io, "exchange", return_value=receipt) as wire:
            transport.release_sprint(self.pid)
            self.assertEqual(wire.call_args.args, (self.pid, b"KEY_RELEASE LK_Key_LeftShift 600\n"))
            wire.return_value = {**receipt, "released": False}
            with self.assertRaises(TargetRuntimeError) as exc:
                transport.release_sprint(self.pid)
            self.assertEqual(exc.exception.code, "movement_stop_unknown")

    def test_live_stop_signal_does_not_leak_to_next_operation(self):
        self.assertFalse(world.signal_stop(self.target))
        with world.stop_channel(self.target) as event:
            self.assertTrue(world.signal_stop(self.target))
            self.assertEqual(win32event.WaitForSingleObject(event, 0), win32event.WAIT_OBJECT_0)
        with world.stop_channel(self.target) as event:
            self.assertEqual(win32event.WaitForSingleObject(event, 0), win32event.WAIT_TIMEOUT)

    def test_no_keyboard_input_to_rebound_process(self):
        self.target.binding.pid += 1
        with self.assertRaises(TargetRuntimeError):
            self.axes.start(0, -1, 500)
        self.keyboard._post.assert_not_called()


class WalkModeTests(unittest.TestCase):
    def test_fixed_mode_requests_target_both_game_systems(self):
        for gait, value in (("walk", b"true"), ("run", b"false")):
            for result in ("requested", "unchanged"):
                with self.subTest(gait=gait, result=result), patch.object(
                    walk_mode.bridge_io, "exchange", return_value={"ok": True, "result": result}
                ) as send:
                    walk_mode.request_gait(52, gait)
                    send.assert_called_once()
                    pid, line = send.call_args.args
                    self.assertEqual(pid, 52)
                    self.assertEqual(send.call_args.kwargs["operation"], "set_gait")
                    self.assertIs(send.call_args.kwargs["mutating"], True)
                    self.assertEqual(line.count(b"\n"), 1)
                    self.assertIn(b"local want = " + value + b" ", line)
                    self.assertIn(b"input:SelectWalk()", line)
                    self.assertIn(b"input:ClearSelectedWalk()", line)
                    self.assertIn(b"facade:SetCharacterWalkMode(want)", line)
                    self.assertNotIn(b"ctrl", line.lower())
                    self.assertNotIn(b"SwitchCharacterWalkMode", line)

    def test_unknown_setting_never_reaches_the_bridge(self):
        with patch.object(walk_mode.bridge_io, "exchange") as send:
            for bad in (None, True, [], "sprint", "keep", "walk\nrun"):
                with self.subTest(bad=bad), self.assertRaises(TargetRuntimeError):
                    walk_mode.request_gait(52, bad)
            send.assert_not_called()

    def test_no_retry_or_key_fallback_on_rejection_or_partial_result(self):
        for result in ("blocked", "unavailable", "unknown", "unknown_after_selection", None, True):
            session = Mock()
            io = world.BackgroundMovement(session, world=Mock())
            reply = {"ok": True, "result": result}
            with self.subTest(result=result), patch.object(io, "gait", return_value="run"), patch.object(
                    walk_mode.bridge_io, "exchange", return_value=reply) as send:
                with self.assertRaises(TargetRuntimeError) as caught:
                    io.set_gait("walk")
                code = ("movement_gait_unavailable" if result in ("blocked", "unavailable", "unknown")
                        else "input_result_unknown")
                self.assertEqual(caught.exception.code, code)
                send.assert_called_once()
                session.press_key.assert_not_called()
                session.key_down.assert_not_called()

    def test_matching_mode_is_a_read_only_check(self):
        io = world.BackgroundMovement(Mock(), world=Mock())
        with patch.object(io, "gait", return_value="walk"), patch.object(world, "request_gait") as set_mode:
            self.assertEqual(io.set_gait("walk"), "walk")
            set_mode.assert_not_called()


class EvidenceTests(unittest.TestCase):
    def sample(self, t, x):
        return Sample(t, Pose(0., 0., (x, 0, 96), 0., (x, 0, 0)), 10.)

    def test_single_speed_spike_and_stale_pose_do_not_confirm_effect(self):
        samples = [self.sample(i*.05, 21*i + (55 if i >= 9 else 0)) for i in range(24)]
        data = measure(samples, 0, 1., forward=1, right=0, sprint_at=0)
        self.assertGreater(data["peak_speed_cm_s"], 800)
        self.assertFalse(data["sprint_observed"])
        self.assertFalse(stationary([self.sample(t, 0) for t in (0, .05, .1, .36)], 0))
        self.assertTrue(stationary([self.sample(t, 0) for t in (0, .05, .1, .16, .21)], 0))

    def test_gait_change_requires_two_separate_game_times(self):
        session = Mock()
        cam = Mock()
        samples = session.motion_sampler.return_value.control_sample
        samples.side_effect = [
            {"quality": "partial", "sample": {"game_time_s": t, "read_ms": 5, "reset": None},
             "control": {"can_move": True}, "support": {"gait": gait}}
            for t, gait in ((1,"walk"), (1,"walk"), (2,"walk"), (3,"walk"), (4,"run"), (5,"run"))]
        io = world.BackgroundMovement(session, world=cam)
        with patch.object(world,"request_gait") as request:
            self.assertEqual(io.set_gait("run"), "run")
            request.assert_called_once_with(cam.pid, "run")
        session.press_key.assert_not_called()
        self.assertEqual(samples.call_count, 6)
        cam.world_frame.assert_not_called()

    def test_ambiguous_gait_does_not_send_ctrl(self):
        session = Mock()
        session.motion_sampler.return_value.control_sample.return_value = {
            "quality": "invalid", "sample": {"reset": "read_failed"}}
        io = world.BackgroundMovement(session, world=Mock())
        with self.assertRaises(TargetRuntimeError):
            io.set_gait("walk")
        session.press_key.assert_not_called()

    def test_task_and_adapter_contract(self):
        task = yaml.safe_load((PLAN/"tasks/background_movement.yaml").read_text(encoding="utf8"))
        config = yaml.safe_load((PLAN/"config.yaml").read_text(encoding="utf8"))
        for inputs in ({"forward": 1, "sprint": True, "jump": True}, {"jump": True},
                       {"operation": "gait", "gait": "run"}, {"operation": "stop"}):
            with self.subTest(inputs=inputs):
                valid, data = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], inputs)
                self.assertTrue(valid, data)
                self.assertEqual(task["steps"]["movement"]["params"].keys(), data.keys())
                adapter = Mock()
                session = adapter.open_session.return_value
                background_movement(adapter, config, **data)
                if inputs.get("operation") == "stop":
                    session.stop_character.assert_called_once_with()
                elif inputs.get("operation") == "gait":
                    session.set_gait.assert_called_once_with("run", auto_release_alt=True)
                else:
                    session.move_character.assert_called_once_with(
                        Move(**inputs), auto_release_alt=True, include_samples=False)
                session.close.assert_called_once()

    def test_conflicting_task_fields_do_not_contact_game(self):
        adapter = Mock()
        for args in (dict(operation="stop", forward=1), dict(operation="gait", gait="keep"),
                     dict(operation="move", forward=1, sprint=True, gait="walk")):
            with self.assertRaises(TargetRuntimeError):
                background_movement(adapter, {}, **args)
        adapter.open_session.assert_not_called()
