"""Direct movement telemetry. Tests never read or control the user's client."""
import json
from pathlib import Path
import os
import unittest
from unittest.mock import Mock, patch

from click.testing import CliRunner
import fastjsonschema
import yaml

from packages.aura_core.scheduler.validation import InputValidator
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.actions.motion_actions import silver_motion_state
from plans.silver_city.src.services import motion_reader, motion_sampler
from plans.silver_city.src.services.camera_controller import Pose
from plans.silver_city.src.services.info_hook_backend import _build_pose_lua, _parse_motion_lua
from plans.silver_city.src.services.motion_reader import MotionReader, align_pose
from plans.silver_city.src.services.motion_sampler import MotionSampler
from plans.silver_city.src.services.motion_state import MotionEstimator
from tools.silver_info import cli


ROOT = Path(__file__).resolve().parents[1]
VALIDATE = fastjsonschema.compile(json.loads((ROOT/"docs/pre-design/movement-state.schema.json").read_text("utf8")))
OBS = json.loads((ROOT/"docs/research/live-motion-observations.json").read_text("utf8"))


def body(x=0., y=0., z=0., yaw=0.):
    return Pose(-10., yaw, (x, y, z+96), 30., (x, y, z))


def flags(pose, **overrides):
    return dict({
        "level": "SP_OW_Main", "center": pose.location, "player_controlled": True, "local_pawn": True,
        "velocity": (0., 0., 0.), "grounded": True, "walking": True, "falling": False, "mode": 6,
        "custom_mode": 0, "can_jump": True, "paused": False, "cursor_visible": False,
        "move_ignored": False, "look_ignored": False, "half_height": 96.,
    }, **overrides)


class SimReader:
    def __init__(self, delay=.01):
        self.generation = 5
        self.pid = 1234
        self.t = 10.
        self.starts = []
        self.delay = delay
        self.override = {}
        self.failure = None

    def prepare(self):
        pass

    def read(self):
        self.starts.append(self.t)
        self.wait(self.delay)
        if self.failure:
            raise TargetRuntimeError(self.failure, "Unavailable")
        player = body()
        return player, flags(player, **self.override)

    def wait(self, dt):
        self.t += dt

    def sampler(self):
        return MotionSampler(self, clock=lambda: self.t, wait=self.wait)


class DirectObservationTests(unittest.TestCase):
    def test_observed_world_combat_is_independent_of_speed_or_menu_state(self):
        query = _build_pose_lua(list(motion_reader.FIELDS), motion=True)
        self.assertIn("EWorldState.EWS_Fight", query)
        estimator = MotionEstimator()
        pose = body()
        for i, (value, expected) in enumerate((("true", True), ("false", False), ("1", None))):
            with self.subTest(value=value):
                frame = _parse_motion_lua("M\tin_combat\t" + value)
                raw = flags(pose, max_speed=500., max_walk_speed=500., walk_selected=False, **frame)
                state = estimator.update(pose, 50*i, 5, raw=raw)
                VALIDATE(state)
                self.assertIs(state["world"]["in_combat"], expected)
                self.assertEqual(state["control"]["context"], "combat" if expected else "world")
                self.assertIs(state["control"]["can_move"], not expected)

    def test_live_jump_fixture_grounded_and_can_jump_lead_height_change(self):
        states = []
        estimate = MotionEstimator()
        for ms, latency, z, vz, grounded, falling, jump, mode, custom, delta, foot_delta in OBS["jump"]:
            actor = body(z=z)
            # Reconstruct the magnitude of the captured centre skew. We do not
            # depend on which way the older centre was offset during descent.
            role = Pose(-10., 0., (0., 0., actor.location[2]+delta), 30., actor.feet)
            raw = flags(actor, grounded=grounded, falling=falling, walking=grounded, can_jump=jump,
                        mode=mode, custom_mode=custom, velocity=(0., 0., vz))
            state = estimate.update(align_pose(role, raw), ms, latency, raw=raw)
            VALIDATE(state)
            self.assertNotEqual(state["quality"], "invalid")
            self.assertEqual(state["sample"]["feet_delta_cm"], foot_delta)
            self.assertEqual(state["velocity"]["source"], "game")
            self.assertEqual(state["support"]["grounded"], grounded)
            self.assertEqual(state["control"]["can_jump"], jump)
            self.assertEqual(state["pose"]["feet_xyz_cm"][2], z)
            states.append(state)
        air = [s for s in states if not s["support"]["grounded"]]
        self.assertEqual((len(states), len(air)), (49, 19))
        self.assertTrue(all(s["stationary"] is False and s["support"]["mode"] == "falling" for s in air))
        self.assertEqual(air[0]["vertical_trend"], "level")
        self.assertEqual({s["vertical_trend"] for s in air}, {"level", "rising", "falling"})
        self.assertTrue(states[-1]["stationary"])
        self.assertTrue(states[-1]["control"]["can_jump"])

    def test_verify_body_against_live_height_not_a_fixed_offset(self):
        role = Pose(2, 5, (10, 9, 120), 3, (10, 9, 30))
        live = flags(role, center=(10, 9, 150), half_height=120, body_yaw=77)
        actual = align_pose(role, live)
        self.assertEqual(actual.location, (10, 9, 150))
        self.assertEqual(actual.character_yaw, 77)
        self.assertEqual(live["center_delta_cm"], 30)
        for edit in ({"local_pawn": False}, {"half_height": 96}, {"body_feet": (9000., 0., 0.)}):
            raw = flags(role, center=(10, 9, 150))
            raw.update(edit)
            value = MotionEstimator().update(align_pose(role, raw), 0, 10, raw=raw)
            VALIDATE(value)
            self.assertEqual(value["sample"]["reset"], "actor_mismatch")
            self.assertIsNone(value["velocity"])
            self.assertIsNone(value["support"])

    def test_no_player_anchor_does_not_mix_unrelated_velocity_or_permissions(self):
        estimator = MotionEstimator()
        raw = {"velocity": (50, 0, 0), "grounded": True, "move_ignored": False, "can_jump": True}
        for i in range(4):
            state = estimator.update(body(y=5*i, yaw=90), 50*i, 10, raw=raw)
        self.assertEqual(state["velocity"]["source"], "feet_delta")
        self.assertAlmostEqual(state["velocity"]["forward_cm_s"], 100)
        self.assertIsNone(state["support"])
        self.assertIsNone(state["control"])
        self.assertEqual(state["quality"], "partial")
        VALIDATE(state)

    def test_cursor_visibility_and_input_filters_are_independent(self):
        for overrides, want in [({}, (True, True)), (dict(cursor_visible=True), (None, None)),
                                (dict(move_ignored=True), (False, True)),
                                (dict(look_ignored=True), (True, False)), (dict(paused=True), (False, False)),
                                (dict(level="OtherLevel"), (None, None))]:
            p = body()
            s = MotionEstimator().update(p, 0., 10., raw=flags(p, **overrides))
            VALIDATE(s)
            self.assertEqual((s["control"]["can_move"], s["control"]["can_look"]), want)
            self.assertIsNone(s["stamina"])
            self.assertIsNone(s["world"]["instance_id"])
            self.assertIsNone(s["progress"])

    def test_grounded_steps_measure_vertical_displacement_without_inventing_a_fall(self):
        for sign, trend in ((1, "rising"), (-1, "falling")):
            estimate = MotionEstimator()
            for i in range(6):
                p = body(20*i, 0, sign*15*i)
                obs = estimate.update(p, 50*i, 11., raw=flags(p, velocity=(450., 0., 0.)))
                VALIDATE(obs)
                if i == 0:
                    self.assertIsNone(obs["velocity"]["feet_3d_cm_s"])
            v = obs["velocity"]
            self.assertEqual(v["xyz_cm_s"], [450., 0., 0.])
            self.assertEqual((v["feet_xy_cm_s"], v["feet_z_cm_s"], v["feet_3d_cm_s"]),
                             (400., sign*300., 500.))
            self.assertEqual(obs["vertical_trend"], trend)
            self.assertTrue(obs["support"]["grounded"])
            self.assertFalse(obs["support"]["falling"])
            after = estimate.update(p, 500., 11., raw=flags(p))
            self.assertTrue(all(after["velocity"][key] is None for key in
                                ("feet_xy_cm_s", "feet_z_cm_s", "feet_3d_cm_s")))

    def test_direct_velocity_retained_separately_from_pose_difference(self):
        estimate = MotionEstimator()
        for i in range(6):
            p = body(x=10*i, yaw=90.)
            s = estimate.update(p, 50*i, 11., raw=flags(p, velocity=(20., -92., 0.)))
        VALIDATE(s)
        self.assertEqual(s["velocity"]["source"], "game")
        self.assertEqual(s["velocity"]["feet_delta_cm_s"], [200., 0., 0.])
        self.assertEqual(s["velocity"]["right_cm_s"], -20)
        self.assertEqual(s["velocity"]["forward_cm_s"], -92)
        self.assertFalse(s["stationary"])

    def test_clock_stall_generation_change_and_map_reset(self):
        estimate = MotionEstimator()
        p = body()
        for i in range(7):
            q = estimate.update(p, i*50, 8, generation=4, raw=flags(p, clock_s=1.))
            VALIDATE(q)
            self.assertIsNone(q["stationary"])
        self.assertTrue(q["sample"]["duplicate"])
        self.assertNotEqual(q["quality"], "ready")
        for t, generation, level, clock_s, reset in [(350, 5, "SP_OW_Main", 2., "binding_changed"),
                (400, 5, "Other", 3., "map_changed"), (450, 5, "Other", 1., "clock_reset")]:
            s = estimate.update(p, t, 10, generation=generation, raw=flags(p, level=level, clock_s=clock_s))
            VALIDATE(s)
            self.assertEqual(s["sample"]["reset"], reset)
            self.assertIsNone(s["velocity"]["baseline_ms"])
            self.assertIsNone(s["stationary"])


class SamplerTests(unittest.TestCase):
    def test_twenty_hertz_pacing_latest_age_and_history_isolation(self):
        reader = SimReader()
        sampler = reader.sampler()
        self.assertIsNone(sampler.latest())
        result = sampler.collect(hz=20, duration_ms=1000, include_samples=True)
        self.assertEqual(result["samples"], 20)
        self.assertAlmostEqual(result["observed_hz"], 20)
        self.assertTrue(result["latest"]["stationary"])
        self.assertEqual(result["latest"]["quality"], "ready")
        for state in result["states"]:
            VALIDATE(state)
        latest = sampler.latest()
        latest["pose"]["yaw"] = 12345
        self.assertNotEqual(sampler.recent()[-1]["pose"]["yaw"], 12345)
        reader.wait(.16)
        self.assertIsNone(sampler.latest())
        self.assertEqual(sampler.latest(300)["quality"], "partial")

    def test_slow_reader_skips_late_ticks(self):
        reader = SimReader(.08)
        result = reader.sampler().collect(hz=20, duration_ms=1000)
        self.assertEqual(result["samples"], 10)
        self.assertAlmostEqual(result["observed_hz"], 10)
        self.assertNotIn("states", result)
        self.assertTrue(all(t - u > .095 for t, u in zip(reader.starts[1:], reader.starts)))

    def test_stream_history_bounded_and_consumer_can_stop(self):
        reader = SimReader()
        sampler = reader.sampler()
        stream = sampler.stream(hz=25, duration_ms=None)
        for _ in range(400):
            next(stream)
        stream.close()
        self.assertEqual(len(sampler.recent()), 256)
        self.assertEqual(sampler.recent()[0]["sample"]["seq"], 144)
        self.assertEqual(len(reader.starts), 400)

    def test_fault_invalidates_cached_pose_and_does_not_replay_on_recovery(self):
        reader = SimReader()
        sampler = reader.sampler()
        sampler.sample()
        reader.failure = "motion_unavailable"
        failure = sampler.sample()
        VALIDATE(failure)
        self.assertIsNone(sampler.latest())
        self.assertIsNone(failure["pose"])
        self.assertEqual(failure["sample"]["error"], reader.failure)
        reader.failure = None
        after = sampler.sample()
        self.assertIsNone(after["stationary"])
        self.assertEqual(after["sample"]["epoch"], 1)
        self.assertIsNone(after["velocity"]["feet_delta_cm_s"])

    def test_permanent_denial_stops_after_one_read(self):
        reader = SimReader()
        reader.failure = "motion_access_denied"
        result = reader.sampler().collect(hz=20, duration_ms=3000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["samples"], 1)
        self.assertEqual(result["latest"]["sample"]["error"], "motion_access_denied")

    def test_movement_consumer_reuses_one_pose_and_honors_controller_lock(self):
        reader = SimReader()
        sampler = reader.sampler()
        self.assertEqual(sampler.movement_pose(reader.pid), body())
        self.assertEqual(len(reader.starts), 1)
        self.assertEqual(sampler.latest()["pose"], body().summary())
        with self.assertRaises(TargetRuntimeError):
            sampler.movement_pose(456)
        self.assertEqual(len(reader.starts), 1)
        reader.override["move_ignored"] = True
        with self.assertRaises(TargetRuntimeError) as exc:
            sampler.movement_pose(reader.pid)
        self.assertEqual(exc.exception.code, "movement_pose_unavailable")

    def test_paused_motion_does_not_block_an_input_owner(self):
        scope = Mock()
        scope.run_control.paused = True
        sampler = SimReader().sampler()
        with patch.object(motion_sampler, "current_operation_scope", return_value=scope):
            with self.assertRaises(TargetRuntimeError) as error:
                sampler.movement_pose(1234)
            self.assertEqual(error.exception.code, "movement_interrupted")
            scope.wait_if_paused.assert_not_called()

    def test_rate_limits_and_malformed_settings(self):
        for args in [dict(hz=True), dict(hz=0), dict(hz=61), dict(duration_ms=0), dict(duration_ms=100.5),
                     dict(duration_ms=None), dict(include_samples=2)]:
            reader = SimReader()
            with self.subTest(args=args), self.assertRaises(TargetRuntimeError):
                reader.sampler().collect(**args)
            self.assertFalse(reader.starts)


class ReadOnlyEndpointTests(unittest.TestCase):
    def test_one_fixed_query_per_sample_without_any_input_or_window_capture(self):
        target = Mock()
        target.binding.pid = os.getpid()
        fields = ["P\tok\t-", "F\tcharacter_location\tok\t0\t0\t96\t-",
                  "F\tfeet_location\tok\t0\t0\t0\t-", "F\tcharacter_rotation\tok\t0\t20\t0\t-",
                  "F\tcamera_location\tok\t-250\t10\t200\t-",
                  "F\tcamera_rotation\tok\t-10\t50\t0\t-", "M\tcenter\t0\t0\t96",
                  "M\tvelocity\t2\t3\t4", "M\tgrounded\ttrue", "M\tcan_jump\tfalse"]
        responses = [{"ok": True, "pid": os.getpid(), "generation": 5, "payload": {"id": "silver_city"}},
                     {"ok": True, "result": "\n".join(fields)}]
        with patch.object(motion_reader.bridge_io, "exchange", side_effect=responses) as wire:
            sampler = MotionSampler(MotionReader(os.getpid(), target=target))
            state = sampler.sample()
        VALIDATE(state)
        self.assertEqual(state["velocity"]["xyz_cm_s"], [2, 3, 4])
        self.assertEqual(state["pose"]["camera_xyz_cm"], [-250, 10, 200])
        self.assertTrue(state["support"]["grounded"])
        self.assertFalse(state["control"]["can_jump"])
        self.assertEqual(wire.call_count, 2)
        self.assertEqual(wire.call_args_list[0].args[1], b"STATUS\n")
        expected = _build_pose_lua(list(motion_reader.FIELDS), motion=True)
        self.assertEqual(wire.call_args_list[1].args[1], ("E 250 "+expected+"\n").encode())
        self.assertTrue(all(not item.kwargs["mutating"] for item in wire.call_args_list))
        self.assertNotIn("GetPlayerCharacter", _build_pose_lua(["feet_location"]))
        self.assertNotIn("Simulate", expected)
        self.assertEqual([c[0] for c in target.method_calls], ["ensure_alive"])

    def test_field_parser_strict_partial_data(self):
        result = _parse_motion_lua("M\tgrounded\tfalse\nM\tcan_jump\t0\nM\tmode\t6\nM\tcustom_mode\t9999\n"
                                   "M\tvelocity\t0\tnan\t1\nM\tclock_s\tinf\nM\tbad\t0\nM\tlevel\tSP_OW_Main")
        self.assertEqual(result, {"grounded": False, "mode": 6, "level": "SP_OW_Main"})

    def test_no_client_selection_when_ambiguous_or_closed(self):
        with patch.object(motion_reader, "find_game_pids", return_value=[1234, 5678]):
            with self.assertRaises(TargetRuntimeError):
                MotionReader()
        with patch.object(motion_reader.bridge_io, "exchange") as wire:
            result = MotionSampler(MotionReader(1234, closed=lambda: True)).collect()
            self.assertEqual(result["latest"]["sample"]["error"], "bridge_closed")
            wire.assert_not_called()

    def test_mock_cli_summary_and_line_stream(self):
        runner = CliRunner()
        for flags in (["--samples"], ["--stream"]):
            run = runner.invoke(cli, ["--backend", "mock", "motion", "--duration-ms", "170", *flags])
            self.assertEqual(run.exit_code, 0, run.output)
            rows = [json.loads(s) for s in run.output.splitlines()] if "--stream" in flags else json.loads(run.output)["states"]
            self.assertGreater(len(rows), 0)
            for row in rows:
                VALIDATE(row)
                self.assertEqual(row["sample"]["source"], "mock")
                self.assertEqual(row["quality"], "partial")
                self.assertIsNone(row["support"])

    def test_aura_shared_read_only_motion_task(self):
        task = yaml.safe_load((ROOT/"plans/silver_city/tasks/silver_motion_state.yaml").read_text("utf8"))
        self.assertEqual(task["meta"]["concurrency"], "shared")
        ok, args = InputValidator(None).validate_inputs_against_meta(
            task["meta"]["inputs"], dict(duration_ms=150, include_samples=True))
        self.assertTrue(ok, args)
        self.assertEqual(args.keys(), task["steps"]["observe"]["params"].keys())
        self.assertEqual(set(args), {"hz", "duration_ms", "include_samples"})
        with patch.dict(os.environ, {"AURA_INFO_BACKEND": "mock", "AURA_INFO_PID": ""}):
            result = silver_motion_state(**args)
        self.assertTrue(result["ok"])
        self.assertEqual(result["latest"], result["states"][-1])
