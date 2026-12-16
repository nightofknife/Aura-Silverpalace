"""Tests for ordered passage, closed-loop steering, route revisions and the task contract."""

import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.movement_actions import follow_ground_path
from plans.silver_city.src.services.drive_command import Drive, direction_keys
from plans.silver_city.src.services.ground_actor import (
    FEATURES,
    KEYS,
    SIZES,
    WEIGHTS,
    GroundActor,
    decode,
    encode,
)
from plans.silver_city.src.services.ground_path import GroundPath, geometry
from plans.silver_city.src.services.path_follower import GroundPathFollower, in_range

PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"


def frame(seq, x=0.0, y=0.0, z=0.0, *, yaw=0.0, vx=0.0, vy=0.0, f=0.0, r=0.0, gait="run", shift=False):
    return dict(
        quality="ready",
        sample=dict(ms=seq * 50, seq=seq),
        pose=dict(feet_xyz_cm=(x, y, z), yaw=yaw, character_yaw=yaw),
        velocity=dict(source="game", xyz_cm_s=(vx, vy, 0.0)),
        command=dict(forward=f, right=r, sprint_requested=shift),
        control=dict(can_look=True, can_move=True, local_pawn=True),
        world=dict(map_id="SP_OW_Main"),
        support=dict(grounded=True, mode="walking", gait=gait),
        stationary=not (vx or vy),
    )


class GroundPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = GroundActor()

    def follow(self, *points, **opts):
        return GroundPathFollower(GroundPath(points), policy=opts.pop("policy", self.net), **opts)

    def test_validated_immutable_route_and_task(self):
        original = [[625, 0, 0], [625, 0, 0], [1040, 0, 0]]
        path = GroundPath(original)
        original[0][0] = 1
        self.assertEqual(path.points_cm, ((625, 0, 0), (1040, 0, 0)))
        adapter = Mock()
        cfg = yaml.safe_load((PLAN / "config.yaml").read_text("utf8"))
        for bad in (
            [],
            [0, 0, 0],
            [[None, 0, 0]],
            [[False, 0, 0]],
            [[math.inf, 0, 0]],
            [[0, 0, 0], [0, 0, 1]],
            [[0, 0, 0], [100, 0, 50]],
            [[1, 2, 3]] * 2049,
        ):
            with self.subTest(bad=str(bad)[:30]), self.assertRaises(TargetRuntimeError):
                follow_ground_path(adapter, cfg, bad)
        for option in (
            dict(steer_camera=1),
            dict(allow_sprint="false"),
            dict(timeout_ms=True),
            dict(pass_radius_cm=130),
            dict(corridor_cm=5),
            dict(radius_cm=0),
        ):
            with self.assertRaises(TargetRuntimeError):
                follow_ground_path(adapter, cfg, [[1, 2, 3]], **option)
        adapter.open_session.assert_not_called()
        y = yaml.safe_load((PLAN / "tasks/follow_ground_path.yaml").read_text("utf8"))
        ok, actual = InputValidator(None).validate_inputs_against_meta(
            y["meta"]["inputs"], dict(points_cm=[[625, 0, 0], [1040, 0, 0]])
        )
        self.assertTrue(ok, actual)
        self.assertEqual(actual.keys(), y["steps"]["follow"]["params"].keys())
        follow_ground_path(adapter, cfg, **actual)
        session = adapter.open_session.return_value
        self.assertEqual(session.follow_ground_path.call_args.args[0], path)
        session.close.assert_called_once()

    def test_version_and_special_link_checked_when_importing(self):
        end = dict(
            feet_cm=[520, 0, 3], radius_xy_cm=30, tolerance_z_cm=13, require_grounded=True, arrival="settled"
        )
        walk = dict(kind="walk", corners_cm=[[0, 0, 3], [520, 0, 3]], end=end)
        route = dict(
            status="ok",
            map_id="SP_OW_Main",
            map_version="current",
            mesh_revision="A",
            route_revision=7,
            segments=[walk],
        )
        ctx = dict(map_version="current", mesh_revision="A")
        p = GroundPath.from_navigation(route, **ctx)
        self.assertEqual((p.revision, p.radius_cm, p.tolerance_z_cm), (7, 30, 13))
        for bad in (
            {"map_version": "old"},
            {"mesh_revision": "B"},
            {"status": "coverage_unknown"},
            {"compact": True},
            {"segments": [walk, {"kind": "vault"}]},
            {"segments": [walk | {"end": end | {"arrival": "trigger"}}]},
            {"segments": [walk | {"end": end | {"feet_cm": [60, 0, 3]}}]},
        ):
            with self.assertRaises(ValueError):
                GroundPath.from_navigation(route | bad, **ctx)

    def test_event_is_a_live_position_not_a_stop(self):
        p = self.follow((305, 0, 0), (616, 0, 0), (936, 0, 0))
        for i in range(46):
            cmd = p(frame(i, i * 20, vx=400, f=1), i * 50)
            self.assertEqual((cmd.forward, cmd.right, cmd.gait), (1, 0, "run"))
        self.assertIsNone(p(frame(46, 920, vx=400, f=1), 2300))
        report = p.report(frame(48, 1058)["pose"], True)
        self.assertTrue(report["path_ok"])
        self.assertFalse(report["position_ok"])
        self.assertEqual(report["error_xy_cm"], 122)
        self.assertEqual([hit["index"] for hit in report["passed"]], [1, 2, 3])
        self.assertEqual([hit["speed_cm_s"] for hit in report["passed"]], [400] * 3)
        self.assertEqual(report["command_revision"], 2)
        self.assertEqual(report["interior_stops"], 0)
        self.assertEqual((report["keyboard_frames"], report["axis_frames"]), (46, 0))

    def test_an_external_policy_can_continue_through_the_last_point(self):
        obs = []

        def always_forward(o):
            obs.append(o)
            return Drive(forward=1, gait="run")

        p = self.follow((260, 0, 0), policy=always_forward)
        for i, x in enumerate([0, 180, 225, 233, 262, 322]):
            self.assertEqual(p(frame(i, x, vx=450, f=1), 50 * i).forward, 1)
        self.assertEqual([v.arrived for v in obs], [False, False, True, True, True, True])
        self.assertEqual([len(v.entered) for v in obs], [0, 0, 1, 0, 0, 0])
        self.assertEqual(p.events[0].error_xy_cm, 35)
        self.assertEqual(p.events[0].feet_cm, (225, 0, 0))
        self.assertTrue(p.report(frame(9, 398)["pose"], False)["path_ok"])

    def test_endpoint_relay_holds_w_until_the_last_route_exits(self):
        from plans.silver_city.src.services.drive_input import DriveInputs
        from plans.silver_city.src.services.drive_recording import DriveLog

        io = Mock()
        log = DriveLog(lambda: 0.0, hz=20, duration_ms=2000, service={}, record=False)
        sender = DriveInputs(io, log)

        def next_path(o):
            if o.revision < 2:
                return GroundPath([(200 * (o.revision + 2), 0, 0)], revision=o.revision + 1)

        p = self.follow(
            (200, 0, 0), on_arrival=next_path, policy=lambda obs: None if obs.arrived else Drive(forward=1)
        )
        sender.start(2000)
        try:
            for i in range(33):
                cmd = p(frame(i, i * 20, vx=400, f=1), i * 50)
                if cmd is None:
                    break
                sender.apply(cmd, decision=i, until_ms=1500)
        finally:
            sender.stop()
        self.assertTrue(sender.released)
        self.assertEqual([hit.revision for hit in p.events], [0, 1, 2])
        self.assertEqual([v.args for v in io.send.call_args_list], [("down", "w"), ("up", "w")])

    def test_entered_route_and_local_sequence_are_independent(self):
        path = GroundPath([(0, 0, 0), (430, 0, 0), (840, 0, 0)], revision=100)
        p = GroundPathFollower(path, policy=lambda obs: Drive(forward=1))
        first = p(frame(0), 0)
        self.assertEqual((first.revision, p.current.revision, p.current.waypoint), (1, 100, 2))
        self.assertEqual(len(p.current.entered), 1)
        self.assertEqual(p(frame(17, 381, vx=430, f=1), 850).revision, 2)
        self.assertFalse(p.retarget(path))
        self.assertTrue(p.retarget(GroundPath([(490, 230, 0)], revision=101)))
        self.assertEqual(p(frame(18, 411, vx=435, f=1), 900).revision, 3)
        self.assertFalse(p.current.arrived)

    def test_on_arrival_replaces_route_before_the_same_action(self):
        next_path = GroundPath([(318, 302, 0), (721, 302, 0)], revision=7)
        ready = Mock(return_value=next_path)
        fn = Mock(side_effect=lambda o: Drive(right=1) if o.revision == 7 else Drive(forward=1))
        p = self.follow((318, 0, 0), policy=fn, on_arrival=ready)
        p(frame(0), 0)
        p(frame(10, 256, vx=444, f=1), 500)
        cmd = p(frame(11, 293, vx=450, f=1), 550)
        self.assertEqual((cmd.forward, cmd.right, cmd.revision, cmd.seq), (0, 1, 1, 11))
        self.assertEqual(ready.call_args.args[0].entered[-1].speed_cm_s, 450)
        self.assertEqual((fn.call_count, ready.call_count), (3, 1))
        self.assertEqual(p.current.revision, 7)
        self.assertFalse(p.current.arrived)
        self.assertEqual(p.current.motion.prev_vx, 444)
        self.assertEqual(p.current.motion.held_ms, 50)
        self.assertFalse(p.retarget(next_path))
        self.assertFalse(p.retarget(GroundPath([(20, 0, 0)], revision=2)))
        self.assertFalse(p.report(frame(12, 721, 302)["pose"], True)["path_ok"])
        self.assertEqual(p.replans, 1)

    def test_early_route_replacement_preserves_history_and_rejects_replay(self):
        p = self.follow((950, 0, 0))
        p(frame(0), 0)
        old = p(frame(6, 110, vx=370, f=1), 300)
        self.assertTrue(p.retarget(GroundPath([(110, 511, 0)], revision=22)))
        p(frame(7, 131, vx=410, f=1), 350)
        self.assertEqual(p.current.motion.prev_vx, 370)
        self.assertEqual(p.current.waypoint, 1)
        self.assertEqual(p.events, [])
        p.policy = lambda o: old
        with self.assertRaises(TargetRuntimeError) as cm:
            p(frame(8, 150, vx=450, f=1), 400)
        self.assertEqual(cm.exception.code, "follow_policy_invalid")

    def test_arrival_with_altitude_and_folded_path(self):
        self.assertTrue(in_range((21, 28, -20), (0, 0, 0), 35, 20))
        self.assertFalse(in_range((21, 28, 20.01), (0, 0, 0), 35, 20))
        self.assertFalse(in_range((21, 28.01, 20), (0, 0, 0), 35, 20))
        p = self.follow((480, 0, 0), (480, 280, 0), (0, 280, 0), (0, 0, 0))
        self.assertEqual(p(frame(0), 0).forward, 1)
        self.assertFalse(p.report(frame(0)["pose"], True)["path_ok"])
        with self.assertRaises(TargetRuntimeError) as e:
            p(frame(1, 0, 270, vy=450, f=1), 50)
        self.assertEqual(e.exception.code, "follow_off_path")
        p = self.follow((420, 0, 0), (780, 0, 0))
        p(frame(0), 0)
        with self.assertRaises(TargetRuntimeError) as e:
            p(frame(20, 510, y=65, vx=450, f=1), 1000)
        self.assertEqual(e.exception.code, "follow_waypoint_missed")

    def test_turn_animation_is_not_a_false_stall(self):
        # A measured 180 degree reversal took over 1.25 s to regain the closest approach.
        p = self.follow((583, 3, 0), (82, 3, 0), (815, 3, 0), policy=lambda obs: Drive(forward=-1))
        p(frame(0), 0)
        for i, x in enumerate([558, 572, 584, 591, 599, 610, 620, 625, 626, 624, 618, 607, 593, 578]):
            p(frame(30 + 2 * i, x, 3, vx=2 if i <= 8 else -120, f=-1), 1500 + i * 100)
        self.assertEqual(p.current.waypoint, 2)
        self.assertEqual(len(p.events), 1)

    def test_state_loss_and_altitude_rejected(self):
        for changes in (
            {"pose": None},
            {"control": None},
            {"velocity": None},
            {"velocity": {"source": "estimated", "xyz_cm_s": [0.0, 0.0, 0.0]}},
            {"stationary": None},
            {"command": None},
            {"quality": "partial"},
            {"support": None},
            {"world": None},
            {"sample": {"seq": 0, "duplicate": True, "ms": 0.0}},
        ):
            with self.assertRaises(TargetRuntimeError):
                self.follow((50, 0, 0), (360, 0, 0))(frame(0) | changes, 0)
        with self.assertRaises(TargetRuntimeError) as e:
            self.follow((600, 0, 200))(frame(0), 0)
        self.assertEqual(e.exception.code, "follow_height_mismatch")
        p = self.follow((450, 0, 0), (900, 0, 0))
        p(frame(1), 0)
        with self.assertRaises(TargetRuntimeError):
            p(frame(1, 50), 50)

    def test_input_is_camera_relative_and_independent_of_world_origin(self):
        a = self.follow((500, 200, 0), (500, 600, 0))
        b = self.follow((-1130, 550, 15), (-1530, 550, 15))
        a(frame(0, vx=310, vy=90, f=1), 0)
        b(frame(0, -930, 50, 15, yaw=90, vx=-90, vy=310, f=1), 0)
        f = encode(a.current)
        np.testing.assert_allclose(f, encode(b.current), atol=1e-6)
        self.assertEqual(f.shape, (len(FEATURES),))
        self.assertTrue(np.isfinite(f).all())
        self.assertEqual(f.dtype, np.float32)
        self.assertAlmostEqual(f[2], math.hypot(500, 200) / 1000, places=5)
        self.assertAlmostEqual(f[4], 0)
        self.assertAlmostEqual(f[5], 1)
        self.assertEqual(self.net.predict(f).shape, (SIZES[-1],))
        np.testing.assert_allclose(self.net.predict(np.stack([f, f]))[0], self.net.predict(f), atol=1.0e-4)

    def test_decode_uses_only_held_key_combinations_and_masks_capabilities(self):
        for k, dirs in enumerate(KEYS):
            scores = np.full(SIZES[-1], -10.0, dtype=np.float32)
            scores[k] = 4
            scores[9:12] = [0, 1, 2]
            scores[12:] = 1.3
            cmd = decode(scores, can_turn=True, allow_sprint=True)
            self.assertEqual((cmd.forward, cmd.right), dirs)
            self.assertEqual(bool(direction_keys(*cmd.axes)), bool(k))
            self.assertEqual(cmd.sprint, bool(k))
            self.assertEqual(cmd.look_yaw, 1.0 if k else 0.0)
            masked = decode(scores, can_turn=False, allow_sprint=False)
            self.assertEqual((masked.look_yaw, masked.sprint, masked.gait), (0.0, False, "run"))
        for bad in ([0.0] * 13, np.full(20, np.nan), np.full(20, np.inf)):
            with self.assertRaises(ValueError):
                decode(bad, can_turn=True, allow_sprint=True)
        for bad in ([0.0] * 19, np.full(len(FEATURES), np.nan)):
            with self.assertRaises(ValueError):
                self.net.predict(bad)

    def test_external_actions_do_not_bypass_safety_limits(self):
        for value in (
            "invalid",
            Drive(forward=1, sprint=True),
            Drive(look_yaw=0.5),
            Drive(jump_id=42),
            Drive(revision=33),
        ):
            with self.subTest(value=value), self.assertRaises(TargetRuntimeError):
                self.follow((600, 0, 0), steer_camera=False, policy=lambda obs: value)(frame(1), 0)
        p = self.follow((600, 0, 0), policy=lambda obs: Drive(forward=0.8, right=0.25))
        self.assertEqual(p(frame(1), 0).forward, 0.8)
        self.assertEqual((p.axis_frames, p.key_frames), (1, 0))
        with self.assertRaises(ValueError):
            self.follow((50, 0, 0), policy=11)
        with self.assertRaises(ValueError):
            self.follow((50, 0, 0), on_arrival=11)

    def test_reject_corrupt_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "bad.npz"
            with np.load(WEIGHTS, allow_pickle=False) as ns:
                data = dict(ns)
            for change in (
                dict(format="bad"),
                dict(features=FEATURES[::-1]),
                dict(w0=np.full_like(data["w0"], np.nan)),
                dict(w1=data["w1"][:2]),
            ):
                np.savez(out, **(data | change))
                with self.assertRaises(ValueError):
                    GroundActor(out)

    def test_turn_uses_segment_geometry_even_with_a_lateral_miss(self):
        p = self.follow((400, 0, 0), (400, 310, 0), (870, 310, 0))
        p(frame(0), 0)
        p(frame(17, 360, 0, vx=420, f=1), 850)
        p(frame(23, 466, 250, vy=380, r=1), 1150)
        self.assertEqual(p.current.waypoint, 2)
        np.testing.assert_allclose(encode(p.current)[-2:], [0, -1], atol=1e-6)
        self.assertLess(encode(p.current)[0], -0.6)

    def test_actor_frame_replay_matches_simulator_input(self):
        live = self.follow((700, 160, 0), (950, 410, 0))
        offline = self.follow((700, 160, 0), (950, 410, 0))
        for i in range(15):
            state = frame(i, x=i * 17, y=i * 3, yaw=5.0, vx=350.0, vy=62.0, f=1)
            cmd = live(state, 50 * i)
            st = offline.history.advance(i * 50, 5.0, 5.0, (350.0, 62.0), "run", 1.0, 0.0, False)
            sim = offline.decide(st, state["pose"]["feet_xyz_cm"], i, 50 * i, stationary=False, can_look=True)
            self.assertEqual(cmd, sim)
            np.testing.assert_array_equal(encode(live.current), encode(offline.current))

    def test_motion_network_needs_no_axis_refresh_for_twelve_degree_target(self):
        p = self.follow((940, 200, 0))
        first = p(frame(0), 0)
        self.assertEqual(direction_keys(*first.axes), ("w",))
        self.assertGreater(first.look_yaw, 0)
        self.assertFalse(first.sprint)
        locked = self.follow((940, 200, 0), steer_camera=False)
        self.assertEqual(locked(frame(0), 0).look_yaw, 0)

    def test_offline_training_rejects_evaluation_and_misaligned_feature_files(self):
        from tools.train_silver_actor import simulated_examples

        obs = self.follow((700, 0, 0))
        obs(frame(0), 0)
        data = dict(
            features=FEATURES,
            split="train",
            source="pc_simulation",
            x=encode(obs.current)[None, :],
            refinements=np.array([[0, 2, -0.5, 3.5]]),
        )
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "rows.npz"
            np.savez(src, **data)
            (_, key, _, yaw), n = simulated_examples(src)
            self.assertEqual((n, int(key[0]), float(yaw[0])), (1, 2, -0.5))
            for bad in (
                dict(split="evaluation"),
                dict(source="game"),
                dict(features=FEATURES[::-1]),
                dict(refinements=np.array([[-1, 8, 0.5, 1.8]])),
            ):
                np.savez(src, **(data | bad))
                with self.assertRaises(ValueError):
                    simulated_examples(src)

    def test_disjoint_replay_rejects_a_renamed_episode_and_changed_source(self):
        from tools.evaluate_silver_actor import verify_freeze

        def digest(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "plans/silver_city/pc_motion/snapshot.py"
            src.parent.mkdir(parents=True)
            src.write_bytes(b"v1")
            index = root / "train.json"
            index.write_text(json.dumps([dict(episode="old", sha256="used")]), encoding="utf8")
            frozen = dict(
                indexed=1,
                sources={"plans.silver_city.pc_motion.snapshot": digest(src)},
                indices=[dict(count=1, path=index.name, sha256=digest(index))],
            )
            fresh = [dict(episode="new", sha256="unseen")]
            self.assertEqual(verify_freeze(frozen, fresh, root), 1)
            for old in [dict(episode="old", sha256="other"), dict(episode="renamed", sha256="used")]:
                with self.assertRaises(ValueError):
                    verify_freeze(frozen, [old], root)
            src.write_bytes(b"v2")
            with self.assertRaises(ValueError):
                verify_freeze(frozen, fresh, root)
            src.write_bytes(b"v1")
            index.write_text("[]", encoding="utf8")
            with self.assertRaises(ValueError):
                verify_freeze(frozen, fresh, root)

    def test_polyline_with_gradual_arc_does_not_hide_a_bend(self):
        leg = 420
        points = []
        x = y = 0
        for theta in (178, -178, -171, -163, -151):
            x += math.cos(math.radians(theta)) * leg
            y += math.sin(math.radians(theta)) * leg
            points.append((x, y, 0))
        legs, ahead = geometry(GroundPath(points), (0.0, 0.0, 0.0))
        self.assertAlmostEqual(sum(q.length for q in legs), 5 * leg)
        self.assertLessEqual(ahead[0], 2 * leg + 1.0e-6)
