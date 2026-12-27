"""PC forward network, ordered path input and independent arrival/aim semantics."""

import math
from pathlib import Path
import unittest
from unittest.mock import Mock

import numpy as np
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.movement_actions import follow_ground_path
from plans.silver_city.src.services.forward_actor import ForwardActor, ForwardAction, decode, rate, FEATURES
from plans.silver_city.src.services.forward_follower import ForwardFollower
from plans.silver_city.src.services.forward_window import angles, aim_error
from plans.silver_city.src.services.ground_path import GroundPath

PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"


def frame(i, x=0.0, y=0.0, z=0.0, *, yaw=0.0, pitch=-11.0, v=0.0, held=False, camera=None, gait="run"):
    return dict(
        quality="ready",
        sample=dict(ms=i * 50.0, seq=i),
        pose=dict(feet_xyz_cm=(x, y, z), yaw=yaw, pitch=pitch, character_yaw=yaw, camera_xyz_cm=camera),
        velocity=dict(source="game", xyz_cm_s=(v, 0.0, 0.0)),
        command=dict(forward=float(held), right=0.0, sprint_requested=False),
        control=dict(can_move=True, local_pawn=True, can_look=True),
        world=dict(map_id="SP_OW_Main"),
        support=dict(grounded=True, mode="walking", gait=gait),
        stationary=v == 0.0,
    )


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.actor = ForwardActor()

    def test_three_outputs_and_independent_axis_zero(self):
        self.assertEqual({rate(x / 100.0) for x in range(-100, 101)}, set(np.arange(-100, 101) / 100))
        self.assertEqual(
            [rate(x) for x in (-3.0, -0.009, 0.003, 0.014, 0.019, 2.0)], [-1.0, -0.01, 0.0, 0.01, 0.02, 1.0]
        )
        for i, gait in enumerate(["stop", "walk", "run", "sprint"]):
            for v in range(-100, 101):
                x = np.zeros(6)
                x[i] = 2
                x[4] = v / 100
                x[5] = -v / 100
                a = decode(x, allow_sprint=True)
                self.assertEqual(a.gait, gait)
                cmd = a.drive()
                self.assertEqual((cmd.forward, cmd.right, cmd.sprint), (int(i > 0), 0, i == 3))
                self.assertEqual((cmd.look_yaw, cmd.look_pitch), (v / 100, -v / 100))
        for bad in (math.nan, True, 1.05, 0.051):
            with self.assertRaises(ValueError):
                ForwardAction("stop", bad, 0.0)
        self.assertEqual(ForwardAction("stop", 0.0, 0.01).drive().look_pitch, 0.01)
        self.assertNotEqual(decode([0, 1, 2, 3, 0, 0], allow_sprint=False).gait, "sprint")

    def test_network_has_no_direction_head(self):
        batch = np.zeros((32, len(FEATURES)), dtype="f")
        self.assertEqual(self.actor.predict(batch).shape, (32, 6))
        with self.assertRaises(ValueError):
            self.actor.predict(batch[:, :-1])
        batch[0, 1] = np.nan
        with self.assertRaises(ValueError):
            self.actor.predict(batch)

    def test_turn_behind_keeps_all_headings_on_one_side_of_seam(self):
        # The next arm starts behind us. Bearings just above/below 180
        # degrees must not command a reversal on the next camera sample.
        path = GroundPath([(-183, 3, 0), (-390, -42, 0), (-650, -120, 0)])
        f = ForwardFollower(path, actor=self.actor)
        for i, yaw in enumerate((0, 2, 4, 7)):
            cmd = f(frame(i, yaw=yaw), i * 50)
            self.assertEqual(cmd.forward, 0)
            self.assertGreater(cmd.look_yaw, 0.5)
            self.assertTrue(all(f.features[FEATURES.index(k)] > 0 for k in ("near", "middle", "far")))

    def test_closed_loop_start_has_remaining_route_and_is_not_a_stop(self):
        p = GroundPath([(500, 0, 0), (900, 370, 0), (420, 690, 0), (0, 0, 0)])
        f = ForwardFollower(p, actor=self.actor)
        cmd = f(frame(0), 0)
        self.assertEqual(f.features[FEATURES.index("remaining")], 1.0)
        self.assertEqual(cmd.forward, 1)
        self.assertFalse(f.arrived)

    def test_alignment_keeps_w_released_then_starts(self):
        f = ForwardFollower(GroundPath([(2300.0, 0.0, 0.0)]), actor=self.actor)
        c = f(frame(0, yaw=79.0), 0)
        self.assertEqual((c.forward, c.right), (0, 0))
        self.assertLess(c.look_yaw, 0)
        c = f(frame(1, yaw=0.0), 50)
        self.assertEqual((c.forward, c.right), (1, 0))

    def test_graded_route_uses_local_height(self):
        choices = []
        for z in (380.0, -380.0):
            f = ForwardFollower(GroundPath([(1500, 0, z)], allow_grade=True), actor=self.actor)
            cmd = f(frame(0), 0)
            choices.append(cmd.look_pitch)
            f(frame(1, x=750, z=z / 2), 50)
            self.assertIsNotNone(f(frame(2, x=760, z=z / 2 + 90), 100))
            self.assertGreater(f.peak_surface_error_cm, 80)
        self.assertGreater(choices[0], 0)
        self.assertLess(choices[1], 0)
        with self.assertRaises(ValueError):
            GroundPath([(0, 0, 0), (0, 0, 500)], allow_grade=True)
        with self.assertRaises(ValueError):
            GroundPath([(0, 0, 0), (35, 0, 500)], allow_grade=True)

    def test_planner_import_keeps_ground_destination_separate_from_view(self):
        end = dict(
            feet_cm=[1300, 0, 120],
            radius_xy_cm=35,
            tolerance_z_cm=20,
            arrival="settled",
            require_grounded=True,
        )
        walk = dict(kind="walk", corners_cm=[[0, 0, 0], [1300, 0, 120.1]], end=end)
        route = dict(
            status="ok",
            map_id="SP_OW_Main",
            map_version="pc",
            mesh_revision="mesh",
            route_revision=6,
            segments=[walk],
        )
        opts = dict(map_version="pc", mesh_revision="mesh")
        with self.assertRaises(ValueError):
            GroundPath.from_navigation(route, **opts)
        p = GroundPath.from_navigation(route, **opts, allow_grade=True, aim_xyz_cm=(1700, 65, 330))
        self.assertEqual(p.points_cm[-1], (1300, 0, 120))
        self.assertEqual(p.aim_xyz_cm, (1700, 65, 330))
        self.assertTrue(p.allow_grade)
        self.assertEqual(p.revision, 6)
        p = GroundPath.from_navigation(route, **opts, allow_grade=True, end_yaw=31, end_pitch=-8)
        self.assertEqual((p.end_yaw, p.end_pitch), (31, -8))

    def test_height_profile_changes_pitch_without_extra_xy_gates_or_online_queries(self):
        # The two endpoints are level but there is a hill between them.
        meta = dict(map_id="SP_OW_Main", map_version="pc", mesh_revision="h", route_revision=8)
        start = dict(feet_cm=[0, 0, 0], surface=20)
        end = dict(
            feet_cm=[1000, 0, 0],
            surface=21,
            radius_xy_cm=35,
            tolerance_z_cm=20,
            arrival="settled",
            require_grounded=True,
        )
        walk = dict(kind="walk", corners_cm=[start["feet_cm"], end["feet_cm"]], end=end, corridor=[20, 21])
        r = dict(meta, status="ok", start=start, segments=[walk])
        planner = Mock(info=meta)
        options = dict(map_version="pc", mesh_revision="h", planner=planner, allow_grade=True)

        def sample(p, **opts):
            x, y, _ = p
            z = 0.35 * min(x, 1000 - x)
            return dict(meta, status="ok", surface=20 if x < 500 else 21, feet_cm=(x, y, z))

        planner.locate.side_effect = sample
        path = GroundPath.from_navigation(r, **options)
        self.assertEqual(len(path.heights_cm[0]), 41)
        self.assertEqual(len(path.points_cm), 2)
        f = ForwardFollower(path, actor=self.actor)
        self.assertGreater(f(frame(0), 0).look_pitch, 0)
        self.assertLess(f(frame(1, x=500, z=175), 50).look_pitch, 0)
        self.assertEqual(f.legs[-1].height_at(500), 175)
        self.assertEqual(len(f.events), 1)
        self.assertEqual(planner.locate.call_count, 40)
        self.assertIsNotNone(f(frame(2, x=511, z=0), 100))
        self.assertGreater(f.peak_surface_error_cm, 160)

        for change in (
            dict(status="ambiguous"),
            dict(surface=99),
            dict(mesh_revision="x"),
            dict(route_revision=7),
            dict(feet_cm=(28, 0, 0)),
        ):
            planner.locate.side_effect = lambda p, **opts: sample(p, **opts) | change
            with self.assertRaises(ValueError):
                GroundPath.from_navigation(r, **options)

    def test_intermediate_height_is_diagnostic_but_grounding_is_required(self):
        p = GroundPath(
            [(0, 0, 0), (400, 0, 0), (950, 0, 0)],
            allow_grade=True,
            heights_cm=((0, 15, 0), (0, 12, 0)),
        )
        f = ForwardFollower(p, actor=self.actor)
        f(frame(0), 0)
        f(frame(1, x=200, z=-8.137, v=450, held=True), 50)
        f(frame(2, x=390, z=-21, v=450, held=True), 100)
        self.assertEqual(len(f.events), 2)
        self.assertAlmostEqual(f.peak_surface_error_cm, 23.137, places=3)
        self.assertIsNotNone(f(frame(3, x=600, z=180, v=450, held=True), 150))
        f = ForwardFollower(p, actor=self.actor)
        f(frame(0), 0)
        not_grounded = frame(1, x=40, z=5)
        not_grounded["support"]["grounded"] = False
        with self.assertRaises(TargetRuntimeError):
            f(not_grounded, 50)
        f = ForwardFollower(p, actor=self.actor)
        self.assertIsNotNone(f(frame(0, z=200), 0))
        self.assertFalse(f.arrived)

    def test_profile_local_height_radius_does_not_change_final_xyz(self):
        p = GroundPath([(0, 0, 0), (500, 0, 0)], allow_grade=True, heights_cm=((0, 0, 0),),
                       tolerance_z_cm=20.)
        f = ForwardFollower(p, actor=self.actor)
        f(frame(0), 0)
        s = frame(1, x=500, z=23)
        f(s, 50)
        self.assertFalse(f.arrived)
        self.assertFalse(f.report(s["pose"], True)["position_ok"])
        f(frame(2, x=500, z=19), 100)
        self.assertTrue(f.arrived)

    def test_no_new_stride_after_requesting_stop(self):
        f = ForwardFollower(GroundPath([(500.0, 0.0, 0.0)]), actor=self.actor)
        self.assertEqual(f(frame(0), 0).forward, 1)
        self.assertEqual(f(frame(1, x=421, v=150, held=True, gait="walk"), 50).forward, 0)
        self.assertIsNotNone(f.release)
        self.assertEqual(f(frame(2, x=451, v=115, gait="walk"), 100).forward, 0)
        self.assertFalse(f.arrived)
        self.assertEqual(f(frame(3, x=473, v=70, gait="walk"), 150).forward, 0)
        self.assertTrue(f.arrived)
        last = frame(7, x=505, gait="walk")
        self.assertIsNone(f(last, 350))
        out = f.report(last["pose"], True)
        self.assertTrue(out["path_ok"] and out["position_ok"])
        self.assertIsNone(out["aim_ok"])

    def test_camera_target_uses_camera_origin_and_stands_still(self):
        p = GroundPath([(0, 0, 0)], aim_xyz_cm=(500, 0, 300))
        self.assertEqual(angles((200, 0, 0), p.aim_xyz_cm, 0, 0), (0.0, 45.0))
        f = ForwardFollower(p, actor=self.actor)
        with self.assertRaisesRegex(TargetRuntimeError, "camera origin"):
            f(frame(0), 0)
        f = ForwardFollower(p, actor=self.actor)
        for i in range(6):
            cmd = f(frame(i, camera=(200, 0, 200)), i * 50)
            self.assertEqual(cmd.forward, 0)
        self.assertGreater(cmd.look_pitch, 0)
        self.assertTrue(f.arrived)
        self.assertFalse(f.report(frame(6, camera=(200, 0, 200))["pose"], True)["aim_ok"])

    def test_angle_target_wrap_and_independent_verification(self):
        p = GroundPath([(0, 0, 0)], end_yaw=-179.0, end_pitch=8.0)
        self.assertEqual(aim_error(p, None, 179.0, -3.0), (2.0, 11.0))
        f = ForwardFollower(p, actor=self.actor)
        for i in range(5):
            cmd = f(frame(i, yaw=-145.0), i * 50)
            self.assertFalse(cmd.forward)
        self.assertLess(cmd.look_yaw, 0)
        self.assertGreater(cmd.look_pitch, 0)
        for i in range(5, 8):
            cmd = f(frame(i, yaw=-179.0, pitch=8.0), i * 50)
        self.assertIsNone(cmd)
        self.assertTrue(f.report(frame(8, yaw=-179.0, pitch=8.0)["pose"], True)["aim_ok"])
        self.assertFalse(f.report(frame(8, yaw=-160.0, pitch=8.0)["pose"], True)["aim_ok"])

    def test_aim_stall_does_not_report_success_or_restart_motion(self):
        p = GroundPath([(0, 0, 0)], end_pitch=60.0)
        f = ForwardFollower(p, actor=self.actor)
        for i in range(35):
            s = frame(i, pitch=35.0)
            c = f(s, i * 50)
            if c is None:
                break
            self.assertEqual((c.forward, c.right, c.look_yaw), (0, 0, 0))
        report = f.report(s["pose"], True)
        self.assertEqual(report["terminal_status"], "aim_stalled")
        self.assertTrue(report["path_ok"] and report["position_ok"])
        self.assertFalse(report["aim_ok"])

    def test_partial_angle_masks_the_unspecified_axis(self):
        actor = Mock(return_value=ForwardAction("stop", 0.45, 0.35))
        for target, rates in ((dict(end_pitch=28), (0, 0.35)), (dict(end_yaw=20), (0.45, 0))):
            f = ForwardFollower(GroundPath([(0, 0, 0)], **target), actor=actor)
            for i in range(6):
                c = f(frame(i), i * 50)
            self.assertEqual((c.look_yaw, c.look_pitch), rates)

    def test_angle_confirmation_requires_consecutive_stationary_frames(self):
        f = ForwardFollower(GroundPath([(0, 0, 0)], end_yaw=0.0), actor=self.actor)
        for i in range(9):
            self.assertIsNotNone(f(frame(i, v=15.0 if i == 6 else 0.0), i * 50))
        self.assertIsNone(f(frame(9), 450))
        self.assertEqual(f.finished, "aimed")

    def test_observation_and_target_validation_precede_movement(self):
        for opts in (
            dict(aim_xyz_cm=[0, 0, 2], end_pitch=0),
            dict(aim_xyz_cm=[0, 2]),
            dict(end_pitch=91),
            dict(end_yaw=181),
            dict(end_pitch=True),
            dict(end_yaw=math.nan),
        ):
            with self.assertRaises(ValueError):
                GroundPath([(2, 0, 0)], **opts)
        f = ForwardFollower(GroundPath([(780, 0, 0)]), actor=self.actor)
        row = frame(0)
        row["control"]["can_look"] = False
        with self.assertRaises(TargetRuntimeError):
            f(row, 0)

    def test_task_accepts_end_angles_and_rejects_incompatible_targets(self):
        y = yaml.safe_load((PLAN / "tasks/follow_ground_path.yaml").read_text("utf8"))
        cfg = yaml.safe_load((PLAN / "config.yaml").read_text("utf8"))
        adapter = Mock()
        ok, args = InputValidator(None).validate_inputs_against_meta(
            y["meta"]["inputs"],
            dict(
                points_cm=[[0, 0, 0], [1200.0, 0.0, 0.0]],
                includes_start=True,
                end_yaw=84.0,
                end_pitch=-12.0,
                timeout_ms=206000,
            ),
        )
        self.assertTrue(ok, args)
        follow_ground_path(adapter, cfg, **args)
        p = adapter.open_session.return_value.follow_ground_path.call_args.args[0]
        self.assertEqual((p.end_yaw, p.end_pitch), (84.0, -12.0))
        self.assertTrue(p.includes_start)
        self.assertEqual(
            adapter.open_session.return_value.follow_ground_path.call_args.kwargs["timeout_ms"], 206000
        )
        for opts in (dict(steer_camera=False), dict(aim_xyz_cm=[100, 2, 300]), dict(timeout_ms=300001)):
            with self.assertRaises(TargetRuntimeError):
                follow_ground_path(adapter, cfg, **(args | opts))
        self.assertEqual(adapter.open_session.call_count, 1)
