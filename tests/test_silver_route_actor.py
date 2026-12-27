"""Deployment contract of the PC line tracker, including missed vertices and intersections."""

from __future__ import annotations
from math import hypot
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.bridge_adapter_service import SilverCitySession
from plans.silver_city.src.services.drive_look import (
    LEGACY_PROFILE,
    PROFILE,
    archive_profile,
    model_calibration,
)
from plans.silver_city.src.services.ground_path import GroundPath, geometry
from plans.silver_city.src.services.route_actor import WEIGHTS, RouteActor
from plans.silver_city.src.services.route_progress import RouteProgress
from plans.silver_city.src.services.route_follower import RouteFollower
from plans.silver_city.src.services.route_resume import resume_ground_path
from plans.silver_city.src.services.route_window import WINDOWS_CM


def state(i, x=0.0, y=0.0, z=0.0, v=450.0, yaw=0.0, pitch=-11.0, gait="run"):
    return dict(
        quality="ready",
        sample=dict(ms=i * 50.0, seq=i),
        pose=dict(feet_xyz_cm=(x, y, z), yaw=yaw, pitch=pitch, character_yaw=yaw),
        velocity=dict(source="game", xyz_cm_s=(v, 0.0, 0.0)),
        command=dict(forward=float(bool(v)), right=0.0, sprint_requested=False),
        control=dict(can_move=True, local_pawn=True, player_controlled=True, can_look=True),
        world=dict(map_id="SP_OW_Main"),
        support=dict(grounded=True, mode="walking", gait=gait),
        stationary=v == 0.0,
    )


class RouteTests(unittest.TestCase):
    def test_weight_rates_and_input_grid_match_the_training_calibration(self):
        with np.load(WEIGHTS, allow_pickle=False) as f:
            self.assertEqual(str(f["format"]), "silver_route_xyz.v2")
            self.assertEqual((int(f["yaw_dps"]), int(f["pitch_dps"]), int(f["look_grid"])), (120, 64, 100))
            self.assertEqual(archive_profile(f), PROFILE)
            values = dict(f)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "mismatch.npz"
            for changed in (
                {"yaw_dps": 60},
                {"pitch_dps": 32},
                {"look_grid": 20},
                {"format": "silver_route_xyz.v1"},
                {"look_profile": LEGACY_PROFILE},
            ):
                np.savez(path, **(values | changed))
                with self.assertRaises(ValueError):
                    RouteActor(path)
        self.assertEqual(RouteActor(WEIGHTS.with_name("route_xyz_v1.npz")).look_profile, LEGACY_PROFILE)
        self.assertEqual(archive_profile({}, examples=True), LEGACY_PROFILE)
        self.assertEqual(archive_profile(model_calibration(), examples=True), PROFILE)
        with self.assertRaises(ValueError):
            archive_profile({"yaw_dps": 120}, examples=True)

    def test_stationary_aim_limits_large_turns_but_keeps_fine_corrections(self):
        f = RouteFollower(GroundPath([(0, 0, 0)], end_yaw=90, end_pitch=20), actor=RouteActor())
        for i in range(5):
            cmd = f(state(i, v=0.0), i * 50.0)
        self.assertEqual((cmd.forward, cmd.look_yaw, cmd.look_pitch), (0, 1.0, 1.0))
        cmd = f(state(5, v=0.0, yaw=89.85, pitch=20.08), 250.0)
        self.assertEqual((cmd.look_yaw, cmd.look_pitch), (0.01, -0.01))
        cmd = f(state(6, v=0.0, yaw=90, pitch=20), 300.0)
        self.assertEqual((cmd.look_yaw, cmd.look_pitch), (0.0, 0.0))

    def test_default_session_reports_one_event_and_holds_no_lateral_keys(self):
        # Exercise session selection and terminal reporting without opening a bridge.
        session = Mock(_camera_enabled=True)

        def drive(follower, *, duration_ms, hz, record, forward_axis):
            self.assertIs(forward_axis, True)
            self.assertIsInstance(follower, RouteFollower)
            self.assertEqual((duration_ms, hz, record), (206000, 20, True))
            for i, x in enumerate([0, 40, 80, 125, 165, 200, 242, 280, 310, 340, 370] + [400] * 12):
                row = state(i, x=x, y=15, v=450 if x < 400 else 0)
                cmd = follower(row, 50 * i)
                if cmd is None:
                    break
                self.assertEqual(cmd.right, 0.0)
                self.assertIn(cmd.forward, (0.0, 1.0))
            self.assertIsNone(cmd)
            return dict(after=row["pose"], stationary=True)

        session.drive_character.side_effect = drive
        path = GroundPath([(100, 0, 0), (260, 0, 0), (400, 0, 0)], pass_radius_cm=1)
        report = SilverCitySession.follow_ground_path(session, path, timeout_ms=206000)
        self.assertEqual(report["tracking"], "polyline")
        self.assertTrue(report["path_ok"] and report["position_ok"])
        self.assertEqual([(e["index"], e["final"]) for e in report["passed"]], [(3, True)])

    def test_new_revision_resets_memory_but_a_rejected_revision_does_not(self):
        f = RouteFollower(GroundPath([(1700, 0, 0)], revision=4), actor=RouteActor())
        for i in range(4):
            f(state(i, x=i * 25), i * 50.0)
        memory = f.actor.memory.copy()
        self.assertFalse(f.retarget(GroundPath([(1800, 0, 0)], revision=4)))
        np.testing.assert_array_equal(memory, f.actor.memory)
        self.assertTrue(f.retarget(GroundPath([(75, 1700, 0)], revision=5)))
        np.testing.assert_array_equal(f.actor.memory, np.zeros(64))
        self.assertIsNone(f.line)
        c = f(state(4, x=75), 200.0)
        self.assertEqual(c.revision, 1)
        self.assertAlmostEqual(f.line.station, 0.0)
        self.assertGreater(f.features[0, 1], 49.0)

    def test_flat_planner_handover_never_targets_the_departed_origin(self):
        end = dict(
            arrival="settled", require_grounded=True, feet_cm=[2400, 0, 0], radius_xy_cm=35, tolerance_z_cm=20
        )
        part = dict(kind="walk", corners_cm=[[0, 0, 0], [1400, 0, 0], [2400, 0, 0]], end=end)
        r = dict(
            status="ok",
            map_id="SP_OW_Main",
            mesh_revision="A",
            map_version="pc",
            route_revision=5,
            segments=[part],
        )
        path = GroundPath.from_navigation(r, map_version="pc", mesh_revision="A")
        f = RouteFollower(path)
        f(state(1, x=180, y=8), 0.0)
        self.assertEqual(f.line.total, 2400.0)
        self.assertEqual(f.line.station, 180.0)
        self.assertTrue(np.all(f.features[:, 0] > 0))
        self.assertEqual(f.events, [])

    def test_world_grade_changes_the_local_route_even_without_native_vertical_speed(self):
        f = RouteFollower(
            GroundPath([(0, 0, 0), (400, 0, 0)], allow_grade=True, heights_cm=((0, 50, 100, 50, 0),))
        )
        f(state(0, pitch=0.0), 0.0)
        np.testing.assert_allclose(f.features[:4, 2], [25, 50, 75, 100])
        f(state(1, x=200, z=100, pitch=0.0), 50.0)
        np.testing.assert_allclose(f.features[:4, 2], [-25, -50, -75, -100])
        np.testing.assert_allclose(f.features[-1], (200.0, 0.0, -100.0))

    def test_unconfirmed_ground_does_not_extend_control_forever(self):
        f = RouteFollower(GroundPath([(1000, 0, 0)]))
        f(state(0), 0.0)
        for i in range(1, 26):
            row = state(i)
            row["support"].update(grounded=False, mode=None, mode_code=6, gait=None, falling=False)
            self.assertEqual(f(row, 50.0 * i).forward, 0)
        row["sample"].update(seq=26, ms=1300.0)
        with self.assertRaises(TargetRuntimeError):
            f(row, 1300.0)

    def test_policy_takes_only_ten_local_xyz_points(self):
        a = RouteActor()
        self.assertEqual(a.horizon_m, 12)
        x = np.zeros((10, 3), np.float32)
        x[:, 0] = WINDOWS_CM[12]
        first = a.step(x)
        self.assertEqual(first.shape, (6,))
        a.step(-x)
        a.reset()
        np.testing.assert_array_equal(first, a.step(x))
        for bad in (np.zeros(30), np.zeros((9, 3)), np.full((10, 3), np.nan)):
            with self.assertRaises(ValueError):
                a(bad)

    def test_current_speed_and_buttons_are_not_actor_inputs(self):
        p = GroundPath([(2200, 0, 0)])
        a, b = RouteFollower(p, actor=RouteActor()), RouteFollower(p, actor=RouteActor())
        s = state(0, v=701.0, gait="sprint")
        s["command"]["sprint_requested"] = True
        a(s, 0)
        b(state(0, v=0.0, gait="walk"), 0)
        np.testing.assert_array_equal(a.features, b.features)
        self.assertEqual(a.action, b.action)
        self.assertEqual(a.features.shape, (10, 3))
        np.testing.assert_allclose(np.linalg.norm(a.features, axis=1), WINDOWS_CM[12], atol=0.001)

    def test_projections_do_not_depend_on_collinear_point_density(self):
        a = RouteFollower(GroundPath([(1800, 0, 0)]))
        b = RouteFollower(GroundPath([(i, 0, 0) for i in range(50, 1801, 50)]))
        for i, x in enumerate(range(0, 1501, 25)):
            s = state(i, x=x, y=min(19, i * 2))
            a(s, i * 50)
            b(s, i * 50)
            self.assertAlmostEqual(a.line.station, b.line.station)
            np.testing.assert_allclose(a.features, b.features, atol=0.001)
            self.assertEqual(a.action, b.action)
        self.assertEqual(a.events, b.events)
        self.assertEqual(a.events, [])

    def test_lateral_drift_above_old_stop_limit_returns_forward_without_a_gate(self):
        f = RouteFollower(GroundPath([(500, 0, 0), (1500, 0, 0), (2800, 0, 0)]))
        for i in range(12):
            f(state(i, x=i * 40), 50 * i)
        cmd = f(state(12, x=540, y=170), 600)
        self.assertIsNotNone(cmd)
        self.assertGreater(f.line.station, 500.0)
        self.assertAlmostEqual(f.line.error, 170.0)
        self.assertTrue(f.window.correcting)
        self.assertTrue(np.all(f.features[:, 0] > 0))
        self.assertTrue(np.all(f.features[:, 1] < 0))
        self.assertEqual(f.events, [])
        self.assertAlmostEqual(f.features[-1, 1], -170.0, places=3)
        self.assertLess(abs(f.features[0, 1]), 170.0)
        f(state(13, x=580, y=6), 650)
        self.assertFalse(f.window.correcting)

    def test_inside_cut_matches_the_outgoing_line_even_with_small_steps(self):
        # Turn a metre before the corner and never pass through its radius.
        for sign in (-1, 1):
            for step in (5, 10, 20, 40):
                route = GroundPath([(1000, 0, 0), (1000, sign * 2000, 0)], pass_radius_cm=1)
                line = RouteProgress(geometry(route, (0.0, 0.0, 0.0))[0])
                for x in range(0, 901, 30):
                    line.project((x, 0.0, 0.0))
                for y in range(step, 401, step):
                    index = line.project((900 + 0.05 * y, sign * y, 0.0))
                    if y >= 160:
                        self.assertEqual(index, 1)
                        self.assertAlmostEqual(line.station, 1000 + y)
                self.assertAlmostEqual(line.error, 80.0)

    def test_no_backtracking_when_paused_beyond_a_vertex(self):
        p = GroundPath(
            [(0, 0, 0), (500, 0, 0), (1200, 0, 0), (1600, 0, 0)],
            allow_grade=True,
            heights_cm=((0, 0), (0, 12, 0), (0, 0)),
        )
        q, ix, added = resume_ground_path(p, 1, (590, 17, 1))
        self.assertEqual(ix, 2)
        self.assertTrue(added)
        self.assertAlmostEqual(q.points_cm[0][0], 590)
        self.assertGreater(q.points_cm[0][2], 0.0)
        self.assertTrue(all(x >= 590 for x, y, z in q.points_cm))
        self.assertEqual(q.points_cm[-1], p.points_cm[-1])
        self.assertGreater(q.revision, p.revision)
        f = RouteFollower(q)
        f(state(0, x=590, y=17, v=0), 0)
        self.assertTrue(np.all(f.features[:, 0] > 0))

    def test_route_crosses_its_start_without_reporting_arrival(self):
        points = [
            (1000, 0, 0),
            (1000, 800, 0),
            (0, 800, 0),
            (0, 0, 0),
            (-1000, 0, 0),
            (-1000, -800, 0),
            (0, -800, 0),
            (0, 0, 0),
        ]
        f = RouteFollower(GroundPath(points))
        i = 0
        p = (0.0, 0.0, 0.0)
        for j, t in enumerate(points):
            for x, y, z in np.linspace(p, t, 26):
                f(state(i, x=float(x), y=float(y)), i * 50)
                if j < 7:
                    self.assertFalse(f.arrived)
                i += 1
            p = t
        self.assertTrue(f.arrived)
        self.assertEqual(len(f.events), 1)
        self.assertAlmostEqual(f.line.station, 7200.0)
        self.assertTrue(f.events[0].final)

    def test_no_false_signal_on_intersection_or_stationary_frames(self):
        path = GroundPath([(1000, 1000, 0), (0, 1000, 0), (1000, 0, 0)])
        legs, _ = geometry(path, (0.0, 0.0, 0.0))
        progress = RouteProgress(legs)
        for i in range(11):
            progress.project((i * 50.0, i * 50.0, 0.0))
        for _ in range(40):
            self.assertEqual(progress.project((500.0, 500.0, 0.0)), 0)
            self.assertAlmostEqual(progress.station, 500.0 * 2**0.5)
        s = progress.station
        progress.project((495.0, 495.0, 0.0))
        self.assertEqual(progress.station, s)

    def test_intermediate_z_and_vertex_radius_are_not_arrival_conditions(self):
        f = RouteFollower(GroundPath([(150, 0, 0), (500, 0, 0)], pass_radius_cm=1))
        for i, x in enumerate([0, 50, 100, 140, 167, 217, 267, 315, 365, 415, 465, 500]):
            f(state(i, x=x, y=8, z=49), 50 * i)
        self.assertFalse(f.arrived)
        self.assertEqual(f.events, [])
        # The first edge starts at the measured feet (0, 8), not at (0, 0).
        self.assertAlmostEqual(f.line.station, hypot(150, 8) + 350.0)
        f(state(12, x=500, z=12), 600)
        self.assertTrue(f.arrived)
        self.assertEqual(len(f.events), 1)

    def test_step_temporarily_releases_input_and_fall_interrupts(self):
        f = RouteFollower(GroundPath([(2000, 0, 0)]))
        f(state(0), 0)
        s = state(1, x=25)
        s["support"].update(grounded=False, mode=None, mode_code=6, gait=None, falling=False)
        c = f(s, 50)
        self.assertEqual((c.forward, c.sprint, c.look_yaw, c.look_pitch), (0, False, 0, 0))
        self.assertEqual(f.ground_waits, 1)
        self.assertIsNotNone(f(state(2, x=80, v=0), 100))
        self.assertIsNone(f.waiting_since)
        s["sample"].update(seq=3, ms=150.0)
        s["support"]["falling"] = True
        with self.assertRaises(TargetRuntimeError):
            f(s, 150)
