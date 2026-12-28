"""Ground telemetry, renewable control leases, state/action alignment. No live client."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import Mock

import fastjsonschema
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.movement_actions import continuous_movement
from plans.silver_city.src.services.camera_controller import Pose
from plans.silver_city.src.services.drive_command import HANDOFF, Drive, DriveScript
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.drive_input import DriveInputs
from plans.silver_city.src.services.drive_recording import DriveLog
from plans.silver_city.src.services.info_hook_backend import _parse_motion_lua
from plans.silver_city.src.services.motion_sampler import MotionSampler
from plans.silver_city.src.services.motion_state import MotionEstimator
from tools.silver_drive_dataset import export, read_episode, responses


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "plans/silver_city"
check_state = fastjsonschema.compile(json.loads((ROOT/"docs/pre-design/movement-state.schema.json").read_text("utf8")))


class Game:
    """Window-free local plant. Control and game speed can change independently."""
    pid = 73
    service = {"generation": 41}
    generation = 41
    camera = True

    def __init__(self):
        self.keys = set()
        self.calls = []
        self.caps = 450
        self.move = self.look = (0., 0.)
        self.x = self.y = 0.
        self.overrides = {}
        self.interrupted = self.ignore_gait = False
        self.released = Event()
        self.sampler = MotionSampler(self)
        self.previous = monotonic()

    def check(self):
        if self.interrupted:
            raise TargetRuntimeError("movement_interrupted", "Manual control.")

    def prepare(self):
        pass

    def read(self):
        now = monotonic()
        dt = now-self.previous
        self.previous = now
        k = self.keys
        vx = (("w" in k)-("s" in k)+self.move[1])*self.caps
        vy = (("d" in k)-("a" in k)+self.move[0])*self.caps
        self.x += vx*dt
        self.y += vy*dt
        pose = Pose(0, 0, (self.x, self.y, 98.), 0., (self.x, self.y, 2.))
        return pose, dict({"clock_s": now, "velocity": (vx, vy, 0.), "level": "SP_OW_Main",
                          "center": pose.location, "aligned": True, "feet_delta_cm": 0.,
                          "local_pawn": True, "player_controlled": True, "grounded": True,
                          "walking": True, "falling": False, "can_jump": True, "max_speed": self.caps,
                          "max_walk_speed": self.caps, "paused": False, "cursor_visible": False,
                          "move_ignored": False, "look_ignored": False}, **self.overrides)

    def send(self, action, value):
        self.calls.append((action, value))
        if action == "down":
            assert value not in self.keys
            self.keys.add(value)
            assert value != "ctrl"
            if value == "left_shift":
                self.caps = 701.003
        elif action == "set_gait":
            if not self.ignore_gait:
                self.caps = {"walk": 150, "run": 450}[value]
        elif action == "up":
            self.keys.remove(value)
            if value == "left_shift":
                self.caps = 450
            if value == "w":
                self.released.set()
        elif action in ("look", "move"):
            setattr(self, action, value)
        elif action != "sprint_release":
            raise AssertionError(action)


class GaitEvidence(unittest.TestCase):
    def test_speed_limit_pair_independent_of_actual_speed(self):
        sim = Game()
        for cap, speed, expected in [(450, 0, "run"), (150, 0, "walk"), (150, 403, "walk"),
                                     (450, 91, "run"), (0, 0, None), (455, 455, None),
                                     (701.00323486328, 502, "sprint"), (777, 700, None), (450, 701, "run")]:
            sim.caps = cap
            sim.overrides["velocity"] = (speed, 0., 0.)
            row = sim.sampler.control_sample(sim.pid)
            check_state(row)
            self.assertEqual(row["support"]["gait"], expected)
            self.assertEqual(row["support"]["mode"], "walking")
            self.assertEqual(row["support"]["max_speed_cm_s"], cap)

    def test_500_limit_requires_aligned_ground_and_explicit_nonwalk_mode(self):
        pose, raw = Game().read()
        base = dict(raw, max_walk_speed=500., max_speed=500.)
        flag = _parse_motion_lua("M\twalk_selected\tfalse")
        s = MotionEstimator().update(pose, 0, 8, raw=base | flag)
        check_state(s)
        self.assertEqual((s["support"]["gait"], s["support"]["gait_source"]), ("run", "walk_mode"))
        for alt in ({}, {"walk_selected":True}, {"walk_selected":False, "max_speed":450.},
                    {"walk_selected":False, "grounded":False}, {"walk_selected":False, "aligned":False}):
            s = MotionEstimator().update(pose, 0, 8, raw=base | alt)
            self.assertIsNone(s["support"]["gait"])

    def test_stair_limit_requires_same_sample_walk_selection(self):
        pose, raw = Game().read()
        base = dict(raw, max_walk_speed=97.5, max_speed=97.5)
        flag = _parse_motion_lua("M\twalk_selected\ttrue")
        self.assertEqual(flag, {"walk_selected": True})
        s = MotionEstimator().update(pose, 0, 8, raw=base | flag)
        check_state(s)
        self.assertEqual((s["support"]["gait"],s["support"]["gait_source"]),("walk","walk_mode"))
        for alt in ({}, {"walk_selected":False}, {"walk_selected":True, "max_speed":115.},
                    {"walk_selected":True,"grounded":False}):
            s=MotionEstimator().update(pose,0,8,raw=base | alt)
            self.assertIsNone(s["support"]["gait"])
            self.assertIsNone(s["support"]["gait_source"])

    def test_missing_conflicting_and_unbound_limits_are_unknown(self):
        pose, raw = Game().read()
        for change in ({"max_speed": None}, {"max_speed": 150}, {"aligned": False}, {"local_pawn": False},
                       {"grounded": False}, {"level": "Other"}, {"falling": True}, {"walking": False}):
            data = MotionEstimator().update(pose, 0, 5, raw=raw | change)
            self.assertIsNone(data["support"]["gait"], change)
            self.assertIsNone(data["support"]["gait_source"], change)
            check_state(data)
        self.assertEqual(_parse_motion_lua("M\tmax_speed\tinf\nM\tmax_walk_speed\t-2"), {})
        self.assertEqual(_parse_motion_lua("M\tmax_speed\t150.0\nM\tmax_walk_speed\t150"),
                         {"max_walk_speed": 150., "max_speed": 150.})


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.game = Game()
        self.log = DriveLog(self.game.sampler.now_ms, hz=20, duration_ms=1500, service={}, record=False)
        self.sender = DriveInputs(self.game, self.log)
        self.sender.start(self.log.now()+1500)

    def tearDown(self):
        if self.sender._worker.is_alive():
            try:
                self.sender.stop()
            except TargetRuntimeError:
                pass

    def apply(self, command, ms=600, **options):
        self.sender.apply(command, decision=1, until_ms=self.log.now()+ms, **options)

    def test_expired_during_focus_check_does_not_post_a_key(self):
        sender = DriveInputs(self.game, self.log)
        sender.now = Mock(side_effect=[100, 141])
        sender._until = 135
        with self.assertRaises(TargetRuntimeError) as exc:
            sender._press("w")
        self.assertEqual(exc.exception.code, "drive_expired")
        self.assertFalse(self.game.calls)

    def test_shared_keys_and_single_shift_release(self):
        self.apply(Drive(forward=1), sprint=True)
        self.apply(Drive(forward=1, right=1), sprint=True)
        self.apply(Drive(forward=1, right=1))
        self.apply(Drive(right=1))
        self.sender.stop()
        self.assertEqual(self.game.calls, [("down","w"),("down","left_shift"),("down","d"),
                                         ("up","left_shift"),("sprint_release","left_shift"),
                                         ("up","w"),("up","d")])

    def test_move_and_look_are_neutralized_independently(self):
        self.apply(Drive(forward=.5, look_yaw=.3))
        self.apply(Drive(forward=.5, look_yaw=.2))
        self.apply(Drive(forward=1))
        self.assertEqual(self.game.calls[4:7], [("move",(0.,0.)),("down","w"),("look",(0.,0.))])
        self.sender.stop()
        self.assertFalse(self.game.keys)

    def test_watchdog_releases_while_user_policy_or_sensor_blocks(self):
        self.apply(Drive(forward=1), ms=80)
        self.assertTrue(self.game.released.wait(.4))
        with self.assertRaisesRegex(TargetRuntimeError, "No fresh control"):
            self.sender.stop()
        self.assertFalse(self.game.keys)

    def test_walk_mode_wait_does_not_block_deadline_release(self):
        send = self.game.send

        def delayed(action, value):
            send(action, value)
            if action == "set_gait":
                self.assertTrue(self.game.released.wait(.5))
                raise TargetRuntimeError("input_result_unknown", "No walk-mode receipt.")

        self.game.send = delayed
        with self.assertRaisesRegex(TargetRuntimeError, "No walk-mode receipt"):
            self.apply(Drive(forward=1, gait="walk"), ms=90, set_gait="walk")
        with self.assertRaisesRegex(TargetRuntimeError, "No fresh control"):
            self.sender.stop()
        self.assertEqual(self.game.calls, [("down", "w"), ("set_gait", "walk"), ("up", "w")])
        self.assertTrue(self.sender.released)

    def test_failed_look_still_attempts_neutral_and_releases_w(self):
        send = self.game.send
        def uncertain(action, value):
            send(action, value)
            if action == "look" and any(value):
                self.assertTrue(self.game.released.wait(.5))
                raise RuntimeError("lost receipt")
        self.game.send = uncertain
        with self.assertRaisesRegex(RuntimeError, "lost receipt"):
            self.apply(Drive(forward=1, look_yaw=.45), ms=90)
        with self.assertRaises(TargetRuntimeError):
            self.sender.stop()
        self.assertEqual(self.game.look, (0.,0.))
        self.assertFalse(self.game.keys)

class ForwardAxisTests(unittest.TestCase):
    def test_combat_during_walk_releases_axis_and_camera_before_any_new_decision(self):
        game = Game()
        game.forward_axis = True
        game.caps = 150
        seen = []

        def policy(state, ms):
            seen.append(ms)
            game.overrides["in_combat"] = True
            return Drive(forward=.35, look_yaw=.5)

        with TemporaryDirectory() as tmp:
            with self.assertRaises(TargetRuntimeError) as error:
                DriveController(game, directory=tmp).run(policy, duration_ms=1200)
            self.assertEqual(error.exception.code, "navigation_combat")
            detail = error.exception.detail
            self.assertTrue(detail["input_released"])
            self.assertEqual(detail["phase"], "active")
            self.assertIsNotNone(detail["feet_cm"])
            self.assertTrue(Path(detail["recording"]).is_file())
        self.assertEqual(len(seen), 1)
        self.assertEqual([val for op, val in game.calls if op == "move"], [(0., .35), (0., 0.)])
        self.assertEqual(game.look, (0., 0.))
        self.assertFalse(game.keys)

    def test_combat_at_warmup_issues_no_action(self):
        game = Game()
        game.overrides["in_combat"] = True
        with self.assertRaises(TargetRuntimeError) as error:
            DriveController(game).run(lambda *_: self.fail("unexpected command"), duration_ms=1000, record=False)
        self.assertEqual(error.exception.code, "navigation_combat")
        self.assertTrue(error.exception.detail["input_released"])
        self.assertFalse(game.calls)

    def test_short_walk_release_is_bounded_and_preserves_camera_and_revision(self):
        from dataclasses import replace
        from plans.silver_city.src.services.forward_axis import ForwardResponse

        response = ForwardResponse()
        stop = Drive(look_yaw=.27, look_pitch=-.04, revision=7, seq=20, expires_ms=600)
        neutral = replace(stop, forward=.01)
        self.assertEqual(response.apply(stop, "walk", 100, held=.35), neutral)
        self.assertTrue(response.braking)
        self.assertEqual(response.apply(stop, "walk", 153, held=.01), neutral)
        self.assertEqual(response.apply(stop, "walk", 200, held=.01), stop)
        self.assertFalse(response.braking)
        self.assertEqual(response.apply(stop, "walk", 250, held=0.), stop)
        self.assertEqual(response.walk_releases, 1)

    def test_walk_release_never_starts_from_idle_or_overrides_boost_neutralization(self):
        from plans.silver_city.src.services.forward_axis import ForwardResponse

        for gait, held in [("walk", 0.), ("walk", .01), ("run", .35), ("sprint", .35),
                           ("walk", .9), ("walk", 1.), (None, .35)]:
            r = ForwardResponse()
            self.assertEqual(r.apply(Drive(), gait, 30, held=held), Drive())
            self.assertEqual(r.walk_releases, 0)
        for new in (.35, .9, 1.):
            r = ForwardResponse()
            self.assertEqual(r.apply(Drive(), "walk", 10, held=.35).forward, .01)
            self.assertEqual(r.apply(Drive(forward=new), "walk", 58, held=.01).forward, new)
            self.assertFalse(r.braking)
        r = ForwardResponse()
        r.apply(Drive(), "walk", 5, held=.35)
        self.assertEqual(r.apply(Drive(), "run", 45, held=.01).forward, 0.)
        self.assertFalse(r.braking)

    def test_forward_axis_walk_finishes_on_neutral_or_normal_callback_completion(self):
        for end in (None, Drive()):
            game = Game()
            game.forward_axis = True
            game.caps = 150
            finished = False
            def policy(state, ms):
                nonlocal finished
                if ms < 280:
                    return Drive(forward=.35, revision=4)
                if end is None:
                    self.assertFalse(finished)
                    finished = True
                    return None
                return Drive(revision=4) if ms < 520 else None
            with self.subTest(end=end), TemporaryDirectory() as tmp:
                report = DriveController(game, directory=tmp).run(policy, duration_ms=1800)
                self.assertTrue(report["released"] and report["stationary"])
                self.assertEqual(report["walk_releases"], 1)
                self.assertEqual(game.calls, [("move", (0., x)) for x in (.35, .01, 0.)])
                path = Path(report["recording"])
                header, frames, inputs = read_episode(path)
                self.assertEqual([e["value"][1] for e in inputs], [.35, .01, 0.])
                self.assertTrue(inputs[1]["walk_release"])
                exported = list(responses((header, frames, inputs)))
                self.assertTrue(any(row["state"].get("walk_release") for row in exported))
                self.assertTrue(any(action.get("walk_release") for row in exported for action in row["actions"]))
                self.assertTrue(any(r["held"] and r["held"]["forward"] == .01 and
                                    not r["state"]["command"]["direction_active"] for r in frames))
                marks = [e for e in map(json.loads, path.read_text("utf8").splitlines()) if e.get("walk_release")]
                self.assertTrue(marks and all(e["command"]["forward"] == .01 for e in marks))

    def test_hard_stop_from_walk_does_not_insert_a_release_window(self):
        game = Game()
        game.forward_axis = True
        game.caps = 150
        def cancel(state, ms):
            if ms >= 200:
                raise TargetRuntimeError("movement_interrupted", "Esc")
            return Drive(forward=.35)
        with self.assertRaisesRegex(TargetRuntimeError, "Esc"):
            DriveController(game).run(cancel, duration_ms=1600, record=False)
        self.assertEqual(game.calls, [("move", (0., .35)), ("move", (0., 0.))])

    def test_repeated_walk_after_boost_does_not_extend_confirmed_sprint(self):
        from plans.silver_city.src.services.forward_axis import ForwardResponse

        response = ForwardResponse()
        boost = Drive(forward=1, sprint=True)
        slow = Drive(forward=1, gait="walk", look_yaw=.2, look_pitch=-.03)
        response.apply(boost, "run", 0)
        # PC pin 11112401, times relative to the same sampler. The first
        # downshift reached the game but the next fresh frame still read 701.
        response.apply(boost, "sprint", 2649)
        self.assertEqual(response.apply(slow, "sprint", 2704).forward, .35)
        waiting = response.apply(slow, "sprint", 2750)
        self.assertEqual((waiting.forward, waiting.look_yaw, waiting.look_pitch), (0., .2, -.03))
        self.assertEqual(response.apply(slow, "sprint", 2804).forward, 0.)
        self.assertEqual(response.apply(Drive(), "run", 2900).forward, 0.)
        self.assertEqual(response.apply(slow, "run", 2950).forward, .35)
        self.assertEqual((response.releases, response.frames), (1, 2))

    def test_run_downshift_does_not_turn_continuous_forward_into_a_stop(self):
        from plans.silver_city.src.services.forward_axis import ForwardResponse
        response = ForwardResponse()
        response.apply(Drive(forward=1, sprint=True), "run", 0)
        run = Drive(forward=1, gait="run", look_yaw=.18)
        for ms in (5253, 5303, 5353, 5403, 5453, 5503, 5553):
            sent = response.apply(run, "sprint", ms)
            self.assertEqual((sent.forward, sent.look_yaw), (.9, .18))
        self.assertEqual((response.releases, response.run_latched_frames), (0, 7))
        self.assertEqual(response.apply(Drive(forward=1, gait="walk"), "sprint", 5603).forward, 0.)
        self.assertEqual(response.apply(Drive(forward=1, gait="walk"), "run", 5753).forward, .35)

    def test_run_replaces_an_in_progress_walk_brake_even_while_sprint_is_still_observed(self):
        from plans.silver_city.src.services.forward_axis import ForwardResponse
        response = ForwardResponse()
        response.apply(Drive(forward=1, sprint=True), "run", 0)
        slow = Drive(forward=1, gait="walk")
        self.assertEqual(response.apply(slow, "sprint", 600).forward, .35)
        self.assertEqual(response.apply(slow, "sprint", 650).forward, 0.)
        normal = Drive(forward=1, gait="run", look_yaw=-.27)
        sent = response.apply(normal, "sprint", 700)
        self.assertEqual((sent.forward, sent.look_yaw, response.waiting), (.9, -.27, False))
        self.assertEqual(response.apply(normal, "run", 750).forward, .9)
        self.assertEqual((response.frames, response.releases, response.run_latched_frames), (1, 1, 1))

    def test_long_sprint_latch_releases_axis_until_the_next_base_gait(self):
        from plans.silver_city.src.services.forward_axis import ForwardResponse
        response = ForwardResponse()
        sprint = Drive(forward=1, sprint=True)
        slow = Drive(forward=1, gait="walk", look_yaw=-.45)
        normal = Drive(forward=1, gait="run")
        self.assertEqual(response.apply(sprint, "run", 0).forward, 1)
        self.assertEqual(response.apply(normal, "sprint", 3900).forward, .9)
        self.assertEqual(response.apply(slow, "sprint", 4000).forward, .35)
        waiting = response.apply(slow, "sprint", 4050)
        self.assertEqual((waiting.forward, waiting.look_yaw), (0., -.45))
        self.assertEqual(response.apply(slow, None, 4100).forward, 0.)
        self.assertEqual(response.apply(normal, "run", 4150).forward, .9)
        self.assertEqual((response.releases, response.frames), (1, 2))
        self.assertEqual(response.apply(sprint, "run", 4200).forward, 1)
        self.assertEqual(response.apply(slow, "sprint", 4250).forward, .35)
        self.assertEqual(response.apply(slow, "walk", 4350).forward, .35)
        self.assertEqual(response.releases, 1)

    def test_axis_maps_all_four_gaits_and_preserves_the_camera(self):
        from plans.silver_city.src.services.forward_axis import axis_command

        cases = [(Drive(), 0), (Drive(forward=1, gait="walk"), .35), (Drive(forward=1, gait="run"), .9),
                 (Drive(forward=1, sprint=True), 1), (Drive(forward=.63), .63)]
        for cmd, expected in cases:
            from dataclasses import replace
            src = replace(cmd, look_yaw=-.25, look_pitch=.07, revision=4, seq=5, expires_ms=990)
            self.assertEqual(axis_command(src), replace(src, forward=expected, gait="keep", sprint=False))
        for cmd in (Drive(right=.1), Drive(forward=-1), Drive(jump_id=1)):
            with self.assertRaises(TargetRuntimeError):
                axis_command(cmd)

    def test_only_changed_axes_are_dispatched_and_no_key_can_leak(self):
        from plans.silver_city.src.services.forward_axis import PROFILE
        game = Game()
        game.forward_axis = True
        with TemporaryDirectory() as tmp:
            seq = DriveScript([dict(forward=1, gait="run", duration_ms=220),
                               dict(forward=1, sprint=True, duration_ms=210),
                               dict(forward=1, gait="walk", duration_ms=200)])
            report = DriveController(game, directory=tmp).run(seq, duration_ms=seq.duration_ms)
            self.assertTrue(report["released"] and report["stationary"])
            self.assertEqual(game.calls, [("move", (0., x)) for x in (.9, 1., .35, 0.)])
            h, frames, inputs = read_episode(Path(report["recording"]))
            self.assertEqual(h["gait_control"], PROFILE)
            self.assertEqual(h["sprint_mode"], "full_axis_action")
            self.assertTrue(any(f["state"]["command"]["sprint_requested"] for f in frames))
            self.assertEqual(len(inputs), 4)

    def test_watchdog_neutralizes_full_axis_without_keyboard(self):
        game = Game()
        game.forward_axis = True
        log = DriveLog(game.sampler.now_ms, hz=20, duration_ms=2000, service={}, record=False, forward_axis=True)
        sender = DriveInputs(game, log)
        sender.start(log.now()+2000)
        sender.apply(Drive(forward=1), decision=1, until_ms=log.now()+100)
        sender._worker.join(.6)
        with self.assertRaisesRegex(TargetRuntimeError, "No fresh control"):
            sender.stop()
        self.assertTrue(sender.released)
        self.assertEqual(game.calls, [("move", (0., 1)), ("move", (0., 0.))])

    def test_forward_stop_alone_can_retry_after_lost_reply_on_same_binding(self):
        from unittest.mock import Mock, patch
        from plans.silver_city.src.services import bridge_io
        from plans.silver_city.src.services.forward_axis import ForwardAxis

        bound = Mock()
        axis = ForwardAxis(71, generation=4, check_binding=bound)
        service = dict(ok=True, pid=71, generation=4, payload=dict(id="silver_city", capabilities=2))
        lost = TargetRuntimeError("input_result_unknown", "stop timed out")
        with patch.object(bridge_io, "exchange", side_effect=[
            dict(ok=True, result="start"), dict(ok=False, reason="timeout"), service, lost,
            service, dict(ok=True, result="stop")
        ]) as send:
            axis.set(1.)
            axis.set(0.)
            axis.set(0.)
        self.assertFalse(axis.active or axis.sprinting)
        self.assertEqual(axis.stop_retries, 2)
        self.assertEqual(bound.call_count, 4)
        self.assertEqual([c.kwargs["operation"] for c in send.call_args_list],
                         ["forward_start", "forward_stop", "status", "forward_stop", "status", "forward_stop"])
        for call in send.call_args_list[1::2]:
            self.assertIn(b'local op = "stop"', call.args[1])
            self.assertIn(b'wasSprint, sprint = true, false', call.args[1])

    def test_forward_stop_refuses_rebinding_and_preserves_unconfirmed_release(self):
        from unittest.mock import Mock, patch
        from plans.silver_city.src.services import bridge_io
        from plans.silver_city.src.services.forward_axis import ForwardAxis

        for pid, generation in ((72, 4), (71, 5), (71, None)):
            service = dict(ok=True, pid=pid, generation=generation, payload=dict(id="silver_city", capabilities=2))
            axis = ForwardAxis(71, generation=4, check_binding=Mock())
            with self.subTest(pid=pid, generation=generation), patch.object(bridge_io, "exchange", side_effect=[
                dict(ok=True, result="start"), dict(ok=False), service
            ]) as send:
                axis.set(.9)
                for command in (0., .9, 1.):
                    with self.assertRaises(TargetRuntimeError) as exc:
                        axis.set(command)
                    self.assertEqual(exc.exception.code, "movement_stop_unknown")
                self.assertEqual(send.call_count, 3)
                self.assertTrue(axis.active)
                self.assertEqual(axis.stop_retries, 0)

    def test_lost_start_is_never_replayed_and_stop_recovery_is_bounded(self):
        from unittest.mock import Mock, patch
        from plans.silver_city.src.services import bridge_io
        from plans.silver_city.src.services.forward_axis import ForwardAxis

        axis = ForwardAxis(71, generation=4, check_binding=Mock())
        service = dict(ok=True, pid=71, generation=4, payload=dict(id="silver_city", capabilities=2))
        with patch.object(bridge_io, "exchange", side_effect=[
            dict(ok=False), dict(ok=False), service, dict(ok=False), service, dict(ok=False)
        ]) as send:
            with self.assertRaises(TargetRuntimeError):
                axis.set(1.)
            with self.assertRaises(TargetRuntimeError) as err:
                axis.set(0.)
            self.assertEqual(err.exception.code, "movement_stop_unknown")
            self.assertEqual(axis.stop_retries, 2)
            self.assertTrue(axis.active and axis.sprinting)
            self.assertEqual([c.kwargs["operation"] for c in send.call_args_list].count("forward_start"), 1)

    def test_axis_sends_the_correct_edges_and_never_an_unbounded_value(self):
        from plans.silver_city.src.services import bridge_io
        from plans.silver_city.src.services.forward_axis import ForwardAxis
        from unittest.mock import patch

        axis = ForwardAxis(71)
        with patch.object(bridge_io, "exchange") as send:
            for bad in (True, -1, 1.25, float("nan"), "1"):
                with self.assertRaises(TargetRuntimeError):
                    axis.set(bad)
            send.assert_not_called()
            send.side_effect = [dict(ok=True,result=s) for s in ("start", "update", "update", "stop")]
            for value in (0., .9, .9, 1., 1., .35, 0., 0.):
                axis.set(value)
            self.assertEqual([c.kwargs["operation"] for c in send.call_args_list],
                             ["forward_start", "forward_update", "forward_update", "forward_stop"])
            for c in send.call_args_list:
                self.assertEqual(c.args[0], 71)
                self.assertIn(b"IA_LeftStickAxis", c.args[1])
                self.assertNotIn(b"SimulateLogicKeyInput", c.args[1])
                self.assertEqual(c.args[1].count(b"\n"), 1)
            self.assertIn(b"wasSprint, sprint = true, false", send.call_args_list[2].args[1])
            self.assertFalse(axis.active)

    def test_axis_lost_receipt_still_stops_both_actions(self):
        from unittest.mock import patch
        from plans.silver_city.src.services import bridge_io
        from plans.silver_city.src.services.forward_axis import ForwardAxis

        axis = ForwardAxis(72)
        with patch.object(bridge_io, "exchange", side_effect=[
            {"ok":True, "result":"blocked"}, {"ok":False}, {"ok":True,"result":"stop"}
        ]) as send:
            with self.assertRaises(TargetRuntimeError):
                axis.set(.35)
            self.assertFalse(axis.active)
            with self.assertRaises(TargetRuntimeError):
                axis.set(1)
            self.assertTrue(axis.active and axis.sprinting)
            axis.set(0)
            self.assertIn(b"wasSprint, sprint = true, false", send.call_args.args[1])
            self.assertEqual(send.call_args.kwargs["operation"], "forward_stop")
            self.assertFalse(axis.active or axis.sprinting)


class DriveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = Game()
        self.drive = DriveController(self.game, directory=self.root)

    def rows(self):
        path, = self.root.glob("*.jsonl")
        return [json.loads(line) for line in path.read_text("utf8").splitlines()]

    def landing_sampler(self):
        self.game.interaction = True
        self.game.check_manual_keys = Mock()
        self.game.overrides["interaction"] = dict(normal=True, busy=False, hidden=False, blocked=False,
            current=-1, cache=True, tick=True, count=0, has=False, menu=True, instance=None)
        previous = MotionSampler(self.game)
        list(previous.stream(hz=20, duration_ms=370))
        self.assertTrue(previous.latest()["stationary"])
        self.game.sampler = MotionSampler(self.game)
        self.drive = DriveController(self.game, directory=self.root)
        return previous

    def test_live_landing_reuses_history_but_decides_from_a_new_frame(self):
        previous = self.landing_sampler()
        last = previous.latest()["sample"]
        seen = []
        result = self.drive.run(lambda state, ms: seen.append(state), duration_ms=500, resume_sampler=previous)
        self.assertTrue(result["resumed"])
        self.assertEqual(len(seen), 1)
        current = seen[0]["sample"]
        self.assertGreater(current["game_time_s"], last["game_time_s"])
        self.assertEqual(current["seq"], 0)
        self.assertGreaterEqual(current["ms"], 0)
        self.assertNotIn("warmup", {r.get("phase") for r in self.rows()})
        self.game.check_manual_keys.assert_called_once()

    def test_new_motion_or_control_change_cannot_start_from_old_landing(self):
        previous = self.landing_sampler()
        self.game.x += 7
        policy = Mock(return_value=Drive(forward=1))
        with self.assertRaises(TargetRuntimeError) as err:
            self.drive.run(policy, duration_ms=400, resume_sampler=previous)
        self.assertEqual(err.exception.code, "drive_state_lost")
        policy.assert_not_called()
        self.assertFalse(self.game.calls)

    def test_expired_landing_and_wrong_pid_or_generation_do_not_seed_a_new_drive(self):
        previous = self.landing_sampler()
        sampler = self.game.sampler
        self.assertIsNone(sampler.inherit_stop(previous, self.game.pid, 42))
        self.assertIsNone(sampler.inherit_stop(previous, self.game.pid+1, self.game.generation))
        sleep(.12)
        result = self.drive.run(lambda *_: None, duration_ms=400, resume_sampler=previous)
        self.assertFalse(result["resumed"])
        self.assertIn("warmup", {r.get("phase") for r in self.rows()})

    def test_turn_switch_restore_and_synchronized_frames(self):
        script = DriveScript([dict(forward=1, duration_ms=200), dict(forward=1, right=1, duration_ms=220,
                                                                   gait="walk", revision=1),
                              dict(right=1, gait="walk", duration_ms=200, revision=1)])
        result = self.drive.run(script, duration_ms=script.duration_ms)
        self.assertEqual(result["gait_after_motion"], "walk")
        self.assertEqual(result["final_gait"], "run")
        self.assertEqual(result["switches"], 2)
        self.assertTrue(result["released"] and result["stationary"])
        self.assertEqual(self.game.calls.count(("down", "w")), 1)
        self.assertEqual([v for op,v in self.game.calls if op=="set_gait"], ["walk","run"])
        self.assertNotIn(("down","ctrl"), self.game.calls)
        self.assertFalse(self.game.keys)
        log = self.rows()
        self.assertTrue(log[-1]["completed"])
        self.assertEqual(log[0]["episode"], result["episode"])
        frames = [row for row in log if row["kind"] == "frame"]
        self.assertEqual(len(frames), result["frames"])
        for row in frames:
            check_state(row["state"])
        moving = [r["state"] for r in frames if r["phase"]=="active" and r["state"]["command"]["direction_active"]]
        self.assertTrue(any(s["support"]["gait"]=="walk" and s["velocity"]["right_cm_s"]>0 for s in moving))
        self.assertTrue(any(r["phase"]=="coast" and not r["state"]["command"]["direction_active"] for r in frames))
        down = next(r for r in log if r.get("operation") == "down")
        self.assertGreater(down["sent_ms"], next(r for r in frames if r["phase"] == "active")["state"]["sample"]["ms"])
        self.assertEqual(len([r for r in log if r["kind"]=="input"]), result["input_events"])
        episode = read_episode(result["recording"])
        pairs = list(responses(episode))
        self.assertTrue(any(x["actions"] for x in pairs))
        self.assertTrue(any(x["state"]["gait"] != x["target"]["gait"] for x in pairs))
        self.assertTrue(all(0 < x["dt_ms"] <= 150 for x in pairs))
        self.assertNotIn("feet_xyz_cm", json.dumps(pairs))
        horizons = (100, 250, 500, 1000)
        windows = list(responses(episode, horizons))
        unique = {(w["seq"], w["horizon_ms"]) for w in windows}
        self.assertEqual(len(unique),len(windows))
        self.assertTrue(any(w["horizon_ms"] == 100 for w in windows))
        for w in windows:
            self.assertLessEqual(abs(w["dt_ms"] - w["horizon_ms"]), min(30, w["horizon_ms"]/4))
            self.assertTrue(all(0 <= a["at_ms"] <= w["dt_ms"] for a in w["actions"]))
            self.assertTrue(all(f["usable"] for f in frames[w["seq"]:w["end_seq"]+1]))
        out = self.root/"training.jsonl"
        report = export([result["recording"]], out)
        self.assertEqual(report["totals"]["pairs"],len(pairs))
        self.assertEqual(len(out.read_text("utf8").splitlines()),len(pairs))
        with self.assertRaises(FileExistsError):
            export([result["recording"]], out)
        with self.assertRaisesRegex(ValueError,"Duplicate episode"):
            export([result["recording"]]*2, self.root/"duplicate.jsonl")
        self.assertFalse((self.root/"duplicate.jsonl.partial").exists())
        original = Path(result["recording"])
        for bad in (log[:-1], [r for r in log if r is not down],
                    [r for r in log if r is not frames[6]]):
            original.write_text("".join(json.dumps(r)+"\n" for r in bad),encoding="utf8")
            with self.assertRaises(ValueError):
                read_episode(original)

    def test_long_route_can_end_early_and_spool_without_stopping_w(self):
        def route(state, ms):
            if ms > 1020:
                return None
            return Drive(forward=1, revision=int(ms>350), seq=state["sample"]["seq"], expires_ms=65000)
        result = self.drive.run(route, duration_ms=70000)
        self.assertFalse(self.drive.log._writer.is_alive())
        self.assertEqual(self.game.calls,[("down","w"),("up","w")])
        self.assertEqual(len(read_episode(result["recording"])[1]),result["frames"])

    def test_explicit_early_stop_and_no_recording(self):
        result = self.drive.run(lambda *_:None,duration_ms=500,record=False)
        self.assertFalse(self.game.calls)
        self.assertEqual(result["input_events"],0)
        self.assertFalse(list(self.root.iterdir()))

    def test_automatic_special_takes_control_and_releases_before_coast(self):
        sample = self.game.sampler.control_sample

        def on_entry(pid):
            state = sample(pid)
            inside = "w" in self.game.keys
            state["interaction"] = {"evidence": {"busy": inside}}
            if inside:
                state["support"]["grounded"] = False
                state["control"]["can_move"] = False
            return state

        self.game.sampler.control_sample = on_entry
        outcome = self.drive.run(lambda *_:Drive(forward=1, look_yaw=.35), duration_ms=1000,
                                 capture_handoff=True)
        self.assertTrue(outcome["released"])
        self.assertFalse(outcome["stationary"])
        self.assertTrue(outcome["handoff"]["interaction"]["evidence"]["busy"])
        self.assertEqual(self.game.calls.count(("down", "w")), 1)
        self.assertFalse(self.game.keys)
        self.assertEqual(self.game.look, (0., 0.))
        self.assertNotIn("coast", {r.get("phase") for r in self.rows()})

    def test_prompt_handoff_releases_sprint_and_look_without_coast_or_gait_input(self):
        sample = self.game.sampler.control_sample

        def prompt(pid):
            state = sample(pid)
            if "left_shift" in self.game.keys:
                state["interaction"] = dict(selection="selected", usable=True, evidence=dict(busy=False))
            return state

        self.game.sampler.control_sample = prompt
        result = self.drive.run(lambda state, ms: HANDOFF if "interaction" in state
                                else Drive(forward=1, sprint=True, look_yaw=.1),
                                duration_ms=1300, capture_handoff=True)
        self.assertFalse(result["handoff"]["stationary"])
        self.assertTrue(result["released"])
        self.assertFalse(self.game.keys)
        self.assertEqual(self.game.look, (0., 0.))
        self.assertFalse(any(op == "set_gait" for op, val in self.game.calls))
        self.assertEqual({r["phase"] for r in self.rows() if r["kind"] == "frame"}, {"warmup", "active"})

    def test_ordinary_drive_cannot_request_prompt_handoff(self):
        with self.assertRaises(TargetRuntimeError) as err:
            self.drive.run(lambda *_: HANDOFF, duration_ms=500)
        self.assertEqual(err.exception.code, "drive_invalid")
        self.assertFalse(self.game.keys)

    def test_jump_not_allowed_if_player_cannot_jump(self):
        self.game.overrides.update(can_jump=False)
        with self.assertRaises(TargetRuntimeError) as fail:
            self.drive.run(lambda *_:Drive(jump_id=0),duration_ms=400)
        self.assertEqual(fail.exception.code,"drive_jump_blocked")
        self.assertFalse(self.game.calls)

    def test_abort_on_control_loss_persists_failed_episode(self):
        def action(state, elapsed):
            self.game.overrides["paused"] = True
            return Drive(forward=1)
        with self.assertRaises(TargetRuntimeError) as error:
            self.drive.run(action, duration_ms=700)
        self.assertEqual(error.exception.code, "drive_state_lost")
        self.assertTrue(error.exception.detail["input_released"])
        self.assertFalse(self.game.keys)
        self.assertFalse(self.rows()[-1]["completed"])
        self.assertTrue(Path(error.exception.detail["recording"]).is_file())
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            read_episode(error.exception.detail["recording"])

    def test_revision_sequence_expiry_and_jump_id(self):
        commands = iter([Drive(forward=1,revision=1,seq=1,jump_id=4),
                         Drive(forward=1,revision=1,seq=2,jump_id=4),
                         Drive(forward=1,revision=2,seq=0,jump_id=4),
                         Drive(right=-1,revision=1,seq=50),
                         Drive(forward=1,revision=2,seq=1),
                         Drive(right=-1,revision=2,seq=1),
                         Drive(forward=1,revision=2,seq=2),
                         Drive(right=1,revision=2,seq=3,expires_ms=1)])
        result = self.drive.run(lambda *_:next(commands,None), duration_ms=900)
        self.assertEqual(result["discarded"], 3)
        self.assertEqual(self.game.calls.count(("down","space")), 1)
        self.assertFalse(any(v in ("a","d") for _,v in self.game.calls))

    def test_unconfirmed_setting_fails_once(self):
        self.game.ignore_gait = True
        with self.assertRaises(TargetRuntimeError) as fault:
            self.drive.run(lambda *_:Drive(gait="walk"), duration_ms=1450, record=False)
        self.assertEqual(fault.exception.code, "drive_gait_unconfirmed")
        self.assertEqual(self.game.calls.count(("set_gait","walk")), 1)
        self.assertFalse(list(self.root.iterdir()))

    def test_late_policy_cannot_publish_old_action(self):
        def action(*_):
            sleep(.18)
            return Drive(forward=1)
        with self.assertRaises(TargetRuntimeError) as fault:
            self.drive.run(action, duration_ms=1000)
        self.assertEqual(fault.exception.code, "drive_expired")
        self.assertTrue(fault.exception.detail["input_released"])
        self.assertFalse(self.game.calls)

    def test_user_cancel_cleans_up_even_during_gait_change(self):
        def action(state, ms):
            if "w" in self.game.keys:
                self.game.interrupted = True
            return Drive(forward=1, gait="walk")
        with self.assertRaises(TargetRuntimeError):
            self.drive.run(action, duration_ms=600)
        self.assertFalse(self.game.keys)
        self.assertEqual(self.game.calls.count(("set_gait","walk")), 1)

    def test_sprint_from_walk_needs_no_run_request(self):
        self.game.caps = 150
        script = DriveScript([dict(forward=1, sprint=True, duration_ms=300),
                              dict(forward=1, duration_ms=200)])
        result = self.drive.run(script, duration_ms=script.duration_ms)
        self.assertEqual((result["initial_gait"],result["gait_after_motion"],result["final_gait"]),
                         ("walk","run","walk"))
        self.assertEqual([v for op,v in self.game.calls if op=="set_gait"],["walk"])
        self.assertEqual(self.game.calls.count(("down","left_shift")),1)
        self.assertEqual(self.game.calls.count(("down","w")),1)
        self.assertEqual(result["switches"],1)
        self.assertEqual(read_episode(result["recording"])[0]["gait_control"],"character_walk_mode")

    def test_reversal_sets_walk_once_and_keeps_it(self):
        script = DriveScript([dict(forward=1, duration_ms=200),
                              dict(forward=-1, gait="walk", duration_ms=250)])
        result = self.drive.run(script, duration_ms=script.duration_ms, restore_gait=False)
        self.assertEqual(result["final_gait"], "walk")
        self.assertEqual(self.game.calls, [("down", "w"), ("up", "w"), ("down", "s"),
                                           ("set_gait", "walk"), ("up", "s")])
        path = Path(result["recording"])
        pairs = list(responses(read_episode(path)))
        self.assertTrue(all(p["gait_control"] == "character_walk_mode" for p in pairs))
        self.assertTrue(any(e["operation"] == "set_gait" for p in pairs for e in p["actions"]))
        rows = self.rows()
        event = next(row for row in rows if row.get("operation") == "set_gait")
        for bad in ("run", "ctrl", "keep"):
            event["value"] = bad
            path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "Invalid walk-mode"):
                read_episode(path)
        event["value"] = "walk"
        del rows[0]["gait_control"]
        path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Invalid walk-mode"):
            read_episode(path)

    def test_long_sprint_can_be_cut_by_explicit_walk_after_shift_release(self):
        send = self.game.send

        def latched(action, value):
            send(action, value)
            if action == "up" and value == "left_shift":
                self.game.caps = 701.003

        self.game.send = latched
        script = DriveScript([dict(forward=1, sprint=True, duration_ms=310),
                              dict(forward=1, gait="run", duration_ms=250),
                              dict(forward=1, gait="walk", duration_ms=340)])
        result = self.drive.run(script, duration_ms=script.duration_ms, restore_gait=False)
        self.assertEqual(self.game.calls, [("down","w"),("down","left_shift"),
                          ("up","left_shift"),("sprint_release","left_shift"),
                          ("set_gait","walk"),("up","w")])
        self.assertEqual(result["final_gait"], "walk")
        self.assertEqual(result["switches"], 1)
        read_episode(result["recording"])

    def test_released_shift_that_registers_late_still_accepts_walk(self):
        from plans.silver_city.src.services.drive_controller import _Gait
        tracker = _Gait()
        tracker.observe("run",0)
        tracker.observe("run",50)
        fast=Drive(forward=1,sprint=True)
        normal=Drive(forward=1,gait="run")
        slow=Drive(forward=1,gait="walk")
        self.assertEqual(tracker.choose(fast,{"w"},50),(True,None))
        tracker.observe("run",100)
        self.assertEqual(tracker.choose(normal,{"w","left_shift"},100),(False,None))
        tracker.observe("run",150)
        self.assertEqual(tracker.choose(normal,{"w"},150),(False,None))
        tracker.observe("sprint",200)
        tracker.observe("sprint",250)
        self.assertEqual(tracker.choose(slow,{"w"},250),(False,"walk"))

    def test_run_request_ends_latched_sprint_once_and_requires_evidence(self):
        send = self.game.send

        def latched(action, value):
            send(action, value)
            if action == "up" and value == "left_shift":
                self.game.caps = 701.003

        self.game.send = latched
        script = DriveScript([dict(forward=1, sprint=True, duration_ms=300),
                              dict(forward=1, gait="run", duration_ms=750)])
        result = self.drive.run(script, duration_ms=script.duration_ms, restore_gait=False)
        self.assertEqual([v for op,v in self.game.calls if op=="set_gait"], ["walk", "run"])
        self.assertEqual(self.game.calls.count(("down", "w")), 1)
        self.assertEqual(result["final_gait"], "run")
        path = Path(result["recording"])
        read_episode(path)
        rows = self.rows()
        request = next(i for i,r in enumerate(rows) if r.get("operation") == "set_gait")
        before = next(r for r in reversed(rows[:request]) if r["kind"] == "frame")
        before["state"]["support"]["gait"] = "run"
        path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Invalid walk-mode request"):
            read_episode(path)

    def test_legacy_ctrl_recording_cannot_be_labeled_direct(self):
        result = self.drive.run(lambda *_: Drive(forward=1), duration_ms=150)
        path = Path(result["recording"])
        rows = self.rows()
        for row in rows:
            if row.get("operation") in ("up", "down"):
                row["value"] = "ctrl"
            if row.get("held"):
                held = row["held"]["keys_since_ms"]
                if "w" in held:
                    held["ctrl"] = held.pop("w")
        path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Unexpected Ctrl"):
            read_episode(path)
        del rows[0]["gait_control"]
        path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
        self.assertEqual(export([path])["episodes"][0]["gait_control"], "ctrl")
        self.assertEqual({p["gait_control"] for p in responses(read_episode(path))}, {"ctrl"})

    def test_script_camera_uses_hundredths_and_keeps_direction_axes_continuous(self):
        script = DriveScript([dict(duration_ms=150,forward=.1234,look_yaw=-.01,look_pitch=.99)])
        cmd = script({}, 95)
        self.assertEqual((cmd.forward,cmd.look_yaw,cmd.look_pitch),(.1234,-.01,.99))

    def test_look_recordings_preserve_v1_and_reject_bad_v2_detents(self):
        script = DriveScript([dict(duration_ms=150, look_pitch=.01, look_yaw=-.01)])
        result = self.drive.run(script, duration_ms=script.duration_ms)
        path = Path(result["recording"])
        header, _, events = read_episode(path)
        self.assertEqual(header["look_response"], dict(profile="pc_look_rate.v2", calls=15, scale=1., gain=8.))
        self.assertEqual(events[0]["value"], [.01, -.01])
        self.assertEqual(events[-1]["value"], [0, 0])
        rows = self.rows()
        def save():
            path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
        first = next(r for r in rows if r["kind"] == "decision")["command"]
        first["look_yaw"] = -.015
        save()
        with self.assertRaisesRegex(ValueError, "Off-grid camera decision"):
            read_episode(path)
        first["look_yaw"] = -.01
        next(r for r in rows if r["kind"] == "input")["value"][1] = -.015
        save()
        with self.assertRaisesRegex(ValueError, "Off-grid camera input"):
            read_episode(path)
        # Older custom policies could log continuous values before quantization.
        first["look_yaw"] = -.015
        rows[0]["look_response"] = dict(profile="pc_look_rate.v1", calls=7, scale=1., gain=4.)
        save()
        self.assertEqual(read_episode(path)[2][0]["value"], [.01, -.015])

    def test_input_validation_precedes_open(self):
        adapter = Mock()
        for args in [[], [dict(forward=1,duration_ms=10)], [dict(duration_ms=100, sprint=True)],
                     [dict(duration_ms=100,forward=True)], [dict(duration_ms=100,right=float("nan"))],
                     [dict(duration_ms=100, bad=True)], [dict(duration_ms=100, revision=-1)],
                     [dict(duration_ms=100, look_pitch=1.4)], [dict(duration_ms=100, gait="unknown")],
                     [dict(duration_ms=100, look_pitch=.015)], [dict(duration_ms=100, look_yaw=-.001)],
                     [dict(duration_ms=100, seq=0)], [dict(duration_ms=100, jump_id=True)],
                     [dict(duration_ms=200),dict(duration_ms=60000)]]:
            with self.subTest(args=args), self.assertRaises(TargetRuntimeError):
                continuous_movement(adapter,{},args)
        adapter.open_session.assert_not_called()

    def test_aura_step_list(self):
        task = yaml.safe_load((PLAN/"tasks/continuous_movement.yaml").read_text("utf8"))
        config = yaml.safe_load((PLAN/"config.yaml").read_text("utf8"))
        steps = [dict(duration_ms=210,forward=1),dict(duration_ms=200,right=1)]
        valid, params = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], {"steps":steps})
        self.assertTrue(valid, params)
        self.assertEqual(params["steps"], steps)
        self.assertEqual(params.keys(),task["steps"]["drive"]["params"].keys())
        adapter = Mock()
        continuous_movement(adapter, config, **params)
        session = adapter.open_session.return_value
        policy = session.drive_character.call_args.args[0]
        self.assertEqual(policy({},209).forward,1)
        self.assertEqual(policy({},210).right,1)
        self.assertIsNone(policy({},410))
        session.close.assert_called_once()
