"""Offline checks for the trained, local ground controller. No game access."""

import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import numpy as np
import yaml
from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.movement_actions import steer_ground
from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.ground_pilot import GroundGoal, GroundPilot
from plans.silver_city.src.services.ground_response import (
    GroundResponse,
    History,
    WEIGHTS,
)


PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"


def frame(seq, x=0.0, y=0.0, vx=0.0, vy=0.0, yaw=0.0, gait="run", forward=0.0, right=0.0, quiet=None):
    return {
        "sample": {"ms": seq * 50.0, "seq": seq, "center_source": "player"},
        "control": {"local_pawn": True, "can_move": True},
        "support": {"grounded": True, "mode": "walking", "gait": gait},
        "pose": {"feet_xyz_cm": [x, y, 0.0], "yaw": yaw, "character_yaw": yaw},
        "command": {"forward": forward, "right": right, "sprint_requested": False},
        "velocity": {"source": "game", "xyz_cm_s": [vx, vy, 0.0]},
        "world": {"map_id": "SP_OW_Main"},
        "quality": "ready",
        "stationary": not (vx or vy) if quiet is None else quiet,
    }


class GroundResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = GroundResponse()

    def test_neutral_and_directional_predictions(self):
        history = History()
        self.assertEqual(self.net.stopping(history.observe(frame(0))), (0.0, 0.0, 0.0))
        for i in range(1, 14):
            st = history.observe(frame(i, vx=450.0, forward=1))
        f, r, spread = self.net.stopping(st)
        self.assertGreater(f, 30)
        self.assertLess(f, 250)
        self.assertLess(abs(r), 1e-4)
        self.assertGreaterEqual(spread, 0)
        y, uncertainty = self.net.rollout(st, [Drive(1), Drive(1, gait="walk"), Drive(0, 1), Drive(0, -1)])
        self.assertEqual(y.shape, (4, 4))
        self.assertTrue(np.isfinite(y).all() and np.isfinite(uncertainty).all())
        self.assertGreater(y[0, 0], y[1, 0])
        self.assertGreater(y[0, 2], y[1, 2])
        self.assertGreater(y[2, 1], 0.0)
        np.testing.assert_allclose(y[2] * [1, -1, 1, -1], y[3], atol=0.002)

    def test_no_world_location_or_future_target_input(self):
        a = History().observe(frame(20, x=18541, y=-240, vx=450, forward=1))
        b = History().observe(frame(20, x=2499, y=33333, vy=450, yaw=90, forward=1))
        np.testing.assert_allclose(self.net.stopping(a), self.net.stopping(b), atol=0.001)
        history = History()
        history.observe(frame(0, vx=100))
        changed = history.observe(frame(1, vx=100, yaw=90))
        self.assertAlmostEqual(changed.prev_vy, -100)
        self.assertAlmostEqual(changed.prev_vx, 0)
        self.assertEqual(history.observe(frame(7, vx=10)).prev_vx, 10)

    def test_incompatible_or_nonfinite_model_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.npz"
            np.savez(path, format="bad")
            with self.assertRaises(ValueError):
                GroundResponse(path)
            with np.load(WEIGHTS, allow_pickle=False) as data:
                weights = dict(data)
            weights["stop_0_0"][0, 0] = float("nan")
            np.savez(path, **weights)
            with self.assertRaises(ValueError):
                GroundResponse(path)

    def test_validated_gait_retarget_and_no_old_direction(self):
        policy = GroundPilot(GroundGoal((740, 0, 0)), model=self.net)
        self.assertEqual(policy(frame(0), 0).gait, "run")
        self.assertEqual(policy(frame(1, x=10, vx=200, forward=1), 50).forward, 1)
        self.assertTrue(policy.retarget(GroundGoal((18, 560, 0), revision=1)))
        self.assertFalse(policy.retarget(GroundGoal((850, 0, 0), revision=0)))
        turn = policy(frame(2, x=18, vx=450, forward=1), 100)
        self.assertGreater(turn.right, 0)
        self.assertEqual(turn.revision, 1)
        self.assertEqual(policy.history.last.prev_vx, 200)
        self.assertTrue(policy.retarget(GroundGoal((-500, 0, 0), revision=2)))
        reverse = policy(frame(3, x=29, vx=370, vy=70, right=1), 150)
        self.assertLess(reverse.forward, 0)
        self.assertEqual(reverse.revision, 2)

    def test_switch_to_walk_and_actual_stop(self):
        p = GroundPilot(GroundGoal((570, 0, 0)), model=self.net)
        p(frame(0), 0)
        near = p(frame(1, x=357, vx=410, forward=1), 50)
        self.assertEqual(near.gait, "walk")
        brake = p(frame(2, x=534, vx=133, gait="walk", forward=1), 100)
        self.assertEqual(brake.forward, 0)
        self.assertIsNotNone(p(frame(3, x=568, vx=25, gait="walk"), 150))
        self.assertIsNone(p(frame(8, x=571, gait="walk"), 400))
        self.assertTrue(p.report(frame(8, x=571)["pose"], True)["position_ok"])
        self.assertFalse(p.report(frame(9, x=617)["pose"], True)["position_ok"])
        self.assertFalse(p.report(frame(9, x=570)["pose"], False)["position_ok"])

    def test_no_ctrl_and_high_speed_reversal_in_the_same_decision(self):
        p = GroundPilot(GroundGoal((780, 0, 0)), model=self.net)
        p(frame(0), 0)
        self.assertTrue(p.retarget(GroundGoal((-50, 0, 0), revision=1)))
        brake = p(frame(12, x=220, vx=450, forward=1), 600)
        self.assertEqual((brake.forward, brake.right, brake.gait), (0, 0, "walk"))
        turn = p(frame(13, x=238, vx=315, gait="walk"), 650)
        self.assertLess(turn.forward, 0.0)
        self.assertEqual(turn.revision, 1)
        self.assertEqual(p.corrections, 0)

    def test_short_leg_does_not_downshift_in_the_middle_of_launch(self):
        p = GroundPilot(GroundGoal((365, 0, 0)), model=self.net)
        p(frame(0), 0)
        moving = p(frame(6, x=72, vx=340, forward=1), 300)
        self.assertEqual(moving.gait, "run")
        slow = p(frame(11, x=149, vx=450, forward=1), 550)
        self.assertEqual(slow.gait, "walk")

    def test_near_target_requests_walk_before_starting_and_keeps_it_on_a_reversal(self):
        p = GroundPilot(GroundGoal((186, 0, 0)), model=self.net)
        prepare = p(frame(0), 0)
        self.assertEqual((prepare.gait, prepare.axes), ("walk", (0, 0)))
        self.assertEqual(p(frame(1, gait="walk"), 50).forward, 1)
        p.retarget(GroundGoal((-300, 0, 0), revision=1))
        turn = p(frame(2, x=15, vx=145, forward=1, gait="walk"), 100)
        self.assertEqual((turn.gait, turn.forward), ("walk", -1))
        p.retarget(GroundGoal((-710, 0, 0), revision=2))
        self.assertEqual(p(frame(3, x=18, vx=-90, forward=-1, gait="walk"), 150).gait, "run")

    def test_sprint_reversal_waits_for_measured_deceleration(self):
        p = GroundPilot(GroundGoal((1150, 0, 0)), model=self.net, allow_sprint=True)
        self.assertTrue(p(frame(0), 0).sprint)
        p.retarget(GroundGoal((-50, 0, 0), revision=1))
        release = p(frame(12, x=240, vx=701, forward=1, gait="sprint"), 600)
        self.assertEqual((release.axes, release.sprint, release.gait), ((0, 0), False, "keep"))
        still_fast = p(frame(17, x=369, vx=410, gait="run"), 850)
        self.assertEqual((still_fast.axes, still_fast.gait), ((0, 0), "keep"))
        prepare = p(frame(19, x=397, vx=210), 950)
        self.assertEqual((prepare.axes, prepare.gait), ((0, 0), "walk"))
        moving = p(frame(20, x=403, vx=178, gait="walk"), 1000)
        self.assertEqual((moving.forward, moving.gait), (-0.85, "walk"))

    def test_short_stride_checks_feasibility_and_requires_confirmed_walk(self):
        for d in (40, 62, 72):
            p = GroundPilot(GroundGoal((d, 0, 0)), model=self.net)
            self.assertIsNone(p(frame(0), 0))
            self.assertEqual(p.phase, "stride_limited")
            self.assertFalse(p.report(frame(0)["pose"], True)["position_ok"])
        p = GroundPilot(GroundGoal((-82, 0, 0)), model=self.net)
        prepare = p(frame(0), 0)
        self.assertEqual((prepare.axes, prepare.gait), ((0.0, 0.0), "walk"))
        step = p(frame(1, gait="walk"), 50)
        self.assertLess(step.forward, -0.90)
        self.assertLess(step.right, 0.0)
        self.assertEqual(step.gait, "walk")
        release = p(frame(2, x=-2, vx=-56, forward=step.forward, right=step.right, gait="walk"), 100)
        self.assertEqual(release.axes, (0.0, 0.0))
        self.assertIsNone(p(frame(40, x=-108, gait="walk"), 2000))
        report = p.report(frame(41, x=-108)["pose"], True)
        self.assertTrue(report["position_ok"])
        self.assertEqual(report["peak_past_goal_cm"], 26)
        self.assertEqual(report["peak_overrun_cm"], 0)
        self.assertEqual(p.report(frame(42, x=-126)["pose"], True)["peak_overrun_cm"], 9)
        self.assertTrue(p.retarget(GroundGoal((480, 0, 0), revision=1)))
        self.assertIsNone(p.step)
        self.assertEqual(p.peak_past_goal, 0)

    def test_near_reversal_can_choose_the_shorter_side_of_the_turn(self):
        p = GroundPilot(GroundGoal((0, 85, 0)), model=self.net)
        s = frame(0, yaw=98.0, gait="walk")
        s["pose"]["character_yaw"] = -79.92
        cmd = p(s, 0)
        self.assertEqual(cmd.gait, "walk")
        self.assertEqual(p.phase, "stride")
        self.assertGreater(p.step["bias_deg"], 10)
        self.assertLessEqual(p.step["estimated_error_cm"], 35)

    def test_sprint_opt_in_and_retarget_mid_coast(self):
        p = GroundPilot(GroundGoal((1100, 0, 0)), model=self.net, allow_sprint=True)
        self.assertTrue(p(frame(0), 0).sprint)
        self.assertFalse(p(frame(1, x=650, vx=701, forward=1, gait="sprint"), 50).sprint)
        p(frame(2, x=1080, vx=120, gait="walk", forward=1), 100)
        self.assertEqual(p.phase, "coast")
        p.retarget(GroundGoal((1800, 0, 0), revision=1))
        self.assertEqual(p(frame(3, x=1090, vx=100, gait="walk"), 150).forward, 1)
        self.assertEqual(p.phase, "approach")

    def test_no_false_success_on_wrong_height_or_unknown_control(self):
        for change in (
            {"quality": "invalid"},
            {"control": {"can_move": False}},
            {"world": {"map_id": "Other"}},
            {"support": {"grounded": False}},
            {"control": None},
            {"pose": None},
            {"velocity": None},
            {"support": frame(0, gait="unmapped")["support"]},
            {"pose": frame(0, x=math.nan)["pose"]},
        ):
            p = GroundPilot(GroundGoal((0, 0, 0)), model=self.net)
            with self.assertRaises(TargetRuntimeError):
                p(frame(0) | change, 0)
        with self.assertRaises(TargetRuntimeError):
            GroundPilot(GroundGoal((0, 0, 600)), model=self.net)(frame(0), 0)

    def test_window_features_reset_after_gap_or_gait_change(self):
        h = History()
        for i in range(9):
            fast = h.observe(frame(i, vx=450, forward=1))
        self.assertEqual(fast.at_limit, 1)
        self.assertEqual(fast.sustained_ms, 400)
        self.assertAlmostEqual(fast.gait_distance, 180)
        slow = h.observe(frame(9, vx=130, forward=1, gait="walk"))
        self.assertEqual(slow.speed_span, 320)
        self.assertEqual(slow.gait_distance, 0)
        self.assertEqual(slow.at_limit, 0)
        gap = h.observe(frame(20, vx=150, gait="walk"))
        self.assertEqual(gap.speed_span, 0)
        self.assertEqual(gap.gait_ms, 0)
        self.assertEqual(gap.avg_speed, 150)

    def test_lateral_jitter_is_not_progress_and_retarget_resets_the_clock(self):
        p = GroundPilot(GroundGoal((800, 0, 0)), model=self.net)
        p(frame(0), 0)
        for i in range(1, 25):
            p(frame(i, x=110, y=i % 5, vy=10, forward=1), i * 50)
        p.retarget(GroundGoal((810, 10, 0), revision=1))
        for i in range(25, 52):
            p(frame(i, x=110, y=i % 5, vy=10, forward=1), i * 50)
        with self.assertRaises(TargetRuntimeError) as caught:
            p(frame(52, x=110, y=3, vy=10, forward=1), 2600)
        self.assertEqual(caught.exception.code, "movement_stalled")
        self.assertEqual(p.phase, "blocked")

    def test_task_validation_before_session_and_manifest_inputs(self):
        adapter = Mock()
        cfg = yaml.safe_load((PLAN / "config.yaml").read_text("utf8"))
        for coord in (math.nan, math.inf, True, "123", None):
            with self.assertRaises(TargetRuntimeError):
                steer_ground(adapter, cfg, coord, 0, 0)
        adapter.open_session.assert_not_called()
        task = yaml.safe_load((PLAN / "tasks/steer_ground.yaml").read_text("utf8"))
        ok, opts = InputValidator(None).validate_inputs_against_meta(
            task["meta"]["inputs"], dict(x_cm=100, y_cm=10, z_cm=0)
        )
        self.assertTrue(ok, opts)
        self.assertEqual(opts.keys(), task["steps"]["steer"]["params"].keys())
        steer_ground(adapter, cfg, **opts)
        session = adapter.open_session.return_value
        self.assertEqual(session.steer_ground.call_args.args[0], GroundGoal((100, 10, 0)))
        session.close.assert_called_once()
