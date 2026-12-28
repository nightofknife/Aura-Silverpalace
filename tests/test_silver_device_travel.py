"""Device control never connects to a game here. Simulate a PC camera and two landing orders."""
import json
import os
import shutil
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.device_navigation import (at_trigger, controlled, descent_coordinates,
                                                              first_leg, forecast, selection)
from plans.silver_city.src.services.device_travel import DeviceTravel
from plans.silver_city.src.services.drive_command import HANDOFF, Drive
from plans.silver_city.src.services.ground_path import GroundPath
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

DOCS = Path(__file__).resolve().parents[1] / "docs/research"
FIELD = json.loads((DOCS / "pc-interaction-ascent-30145.json").read_bytes())
DOWN = json.loads((DOCS / "pc-interaction-descent-30138.json").read_bytes())
DIRECT = json.loads((DOCS / "pc-device-direct-30138.json").read_bytes())
ORIGIN = FIELD["action"]["initial_feet_cm"]
FORECAST = FIELD["forecast"]
GOAL = FORECAST["expected_feet_cm"]
AIM = FORECAST["aim_xyz_cm"]
SCOPE = {k: FORECAST[k] for k in ("mesh_revision", "map_id", "map_version")}
SCOPE["rapid_ascent_revision"] = "fixture"


def segment():
    trigger = dict(feet_cm=FIELD["trigger_cm"], surface=123, aim_xyz_cm=AIM, arrival="trigger",
                   radius_xy_cm=35, tolerance_z_cm=20, require_grounded=True)
    return dict(kind="SMRapidAscent", device=FORECAST["device"], link_id=FORECAST["link_id"],
                setup_id=30145, template_id=241503101, trigger=trigger, from_surface=123,
                end=dict(feet_cm=GOAL, surface=6683908, radius_xy_cm=35, tolerance_z_cm=20),
                to_surface=6683908, recheck_before_use=True, trigger_radius_cm=200,
                rapid_ascent_revision="fixture", aim_xyz_cm=AIM)


def world(feet=ORIGIN, *, busy=False, grounded=True, stationary=True):
    interaction = deepcopy(FIELD["before"])
    interaction["evidence"]["busy"] = busy
    return dict(quality="ready", world=dict(map_id="SP_OW_Main"),
                sample=dict(source="live", center_source="player", read_ms=6, generation=1, epoch=0,
                            duplicate=False, ms=0., game_time_s=1., seq=1),
                control=dict(context="world", local_pawn=True, player_controlled=True, paused=False,
                             can_move=True, can_look=True, cursor_visible=False),
                support=dict(grounded=grounded, falling=not grounded, gait="run"), stationary=stationary,
                pose=dict(feet_xyz_cm=list(feet), camera_xyz_cm=[135642, 19566, 32253], yaw=-45., pitch=-25.),
                interaction=interaction)


class FakeSession:
    def __init__(self):
        self.live = world()
        self.seq = 0
        self.sent = []
        self.turns = []
        self.final_change = None
        self.age = 6
        self.flight = [
            world(busy=True, grounded=False, stationary=False),
            world(GOAL, busy=True, grounded=False),
            world(GOAL, busy=True, grounded=True),
            world(GOAL, busy=False, grounded=False),
            world(GOAL, stationary=False),
            world(GOAL), world(GOAL), world(GOAL),
        ]

    def frame(self, state):
        self.seq += 1
        copy = deepcopy(state)
        copy["sample"].update(seq=self.seq, ms=self.seq*50, game_time_s=1+self.seq*.05)
        return copy

    def motion_sampler(self, **kwargs):
        return self

    def now_ms(self):
        return self.seq*50 + self.age

    def stream(self, **kwargs):
        if self.sent:
            for state in self.flight:
                yield self.frame(state)
        else:
            for _ in range(12):
                yield self.frame(self.live)

    def sample(self):
        state = self.frame(self.live)
        if self.final_change:
            self.final_change(state)
        return state

    def drive_character(self, policy, *, interaction, **kwargs):
        assert interaction
        assert kwargs["forward_axis"] and not kwargs["restore_gait"]
        for tick in range(96):
            frame = self.frame(self.live)
            cmd = policy(frame, tick*50)
            if cmd is HANDOFF:
                assert kwargs["capture_handoff"]
                kwargs["on_handoff"](self)
                return dict(released=True, stationary=False, background=True, system_input=False, handoff=frame)
            if cmd is None:
                break
            assert not (cmd.forward or cmd.right or cmd.sprint or cmd.jump_id)
            self.turns.append(cmd)
            p = self.live["pose"]
            p["yaw"] += 6*cmd.look_yaw
            p["pitch"] += 3.2*cmd.look_pitch
        return dict(released=True, stationary=True, background=True, system_input=False)

    def press_key(self, key, presses):
        self.sent.append((key, presses))


class DeviceTravelTests(TestCase):
    def setUp(self):
        self.game = FakeSession()
        self.action = segment()
        self.route = dict(**SCOPE, route_revision=8, status="ok")
        self.nav = Mock()
        self.nav.info = SCOPE
        link = dict(kind="SMRapidAscent", link_id=FORECAST["link_id"], landing_cm=GOAL, to_surface=6683908,
                    source_trigger=dict(instance_id=30145, interacting_object_id=241503101, xyz_cm=FIELD["trigger_cm"]),
                    source_landing=dict(instance_id=30145, interacting_object_id=241503101,
                                        xyz_cm=FORECAST["configured_target_cm"]))
        self.nav.connections.return_value = dict(**SCOPE, status="ok", links=[link])
        self.nav.locate.side_effect = lambda p: dict(**SCOPE, status="ok", route_revision=8, requested_cm=p,
                                                      surface=6683908 if p == GOAL else 123)
        self.nav.update.return_value = dict(status="airborne", pending_link=FORECAST["link_id"])
        self.trip = DeviceTravel(self.game, self.nav, check=lambda: None, devices=["SMRapidAscent"])

    def test_combat_preempts_a_selected_device_and_never_presses_f(self):
        self.game.live["world"]["in_combat"] = True
        with self.assertRaises(TargetRuntimeError) as error:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(error.exception.code, "navigation_combat")
        self.assertFalse(self.game.sent or self.game.turns)
        self.nav.update.assert_not_called()

    def test_already_selected_skips_camera_and_waits_for_ground_plus_free_control(self):
        self.game.live["pose"]["yaw"] = -142.
        self.game.final_change = lambda s:s["pose"].update(yaw=100.)
        last = self.trip.transfer(self.route, self.action)
        self.assertTrue(controlled(last))
        self.assertEqual(last["pose"]["feet_xyz_cm"], GOAL)
        self.assertEqual(self.game.sent, [("f", 1)])
        self.assertEqual(self.game.turns, [])
        self.assertEqual(self.trip.transfers[0]["elapsed_ms"], 8*50-6)
        self.assertTrue(self.trip.transfers[0]["check"]["position_ok"])
        self.nav.update.assert_called_once_with(8, ORIGIN, grounded=False)

    def test_ordered_trip_does_not_allow_duplicates_or_substitution(self):
        link = self.action["link_id"]
        for invalid in ([], [""], [link, link], link):
            with self.assertRaises(ValueError):
                self.trip.run(GOAL, via_devices=invalid)
        with self.assertRaises(ValueError):
            self.trip.run(GOAL, via_devices=[link], trial=dict(setup_id=30145))
        self.nav.plan.return_value = dict(self.route, segments=[dict(kind="walk")])
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.run(GOAL, via_devices=[link])
        self.assertEqual(err.exception.code, "navigation_scope")
        self.assertFalse(self.game.sent or self.game.turns)

    def test_active_prompt_does_not_require_rest_or_a_new_sampler(self):
        self.game.live = world(stationary=False)
        self.game.live["velocity"] = dict(source="game", xy_cm_s=450.)
        self.trip.sampler = self.game
        self.game.motion_sampler = Mock(side_effect=AssertionError("lost the running clock"))
        self.trip.stand = Mock(side_effect=AssertionError("waited for a stop"))
        self.trip.aim = Mock(side_effect=AssertionError("unnecessary alignment"))
        frame = self.game.frame(self.game.live)
        self.game.live["pose"]["feet_xyz_cm"][0] += 12
        result = self.trip.transfer(self.route, self.action, handoff=frame)
        self.assertTrue(controlled(result))
        self.assertEqual(self.game.sent, [("f", 1)])
        receipt, = self.trip.transfers
        self.assertEqual(receipt["prediction"]["origin_cm"], self.game.live["pose"]["feet_xyz_cm"])
        self.assertNotEqual(receipt["prediction"]["origin_cm"], frame["pose"]["feet_xyz_cm"])
        self.assertFalse(receipt["timing"]["stationary_before_f"])
        self.assertEqual(receipt["timing"]["speed_before_f_cm_s"], 450.)
        self.assertEqual(receipt["timing"]["from_selection_ms"], 56.)

    def test_active_prompt_still_rejects_loss_of_selection_and_position_jump(self):
        self.game.live = world(stationary=False)
        self.game.live["velocity"] = dict(source="game", xy_cm_s=150.)
        self.trip.sampler = self.game
        for mutate in (lambda s: s["interaction"].update(usable=False),
                       lambda s: s["pose"]["feet_xyz_cm"].__setitem__(0, ORIGIN[0]+65),
                       lambda s: s["support"].update(grounded=False)):
            self.game.final_change = mutate
            with self.assertRaises(TargetRuntimeError) as err:
                self.trip.transfer(self.route, self.action, handoff=self.game.frame(self.game.live))
            self.assertEqual(err.exception.code, "device_selection_changed")
        self.assertFalse(self.game.sent)

    def test_start_looking_at_release_and_handoff_before_stopping(self):
        self.game.live = world(stationary=False)
        self.game.live["interaction"]["usable"] = False
        actor = Mock(release=dict(ms=0), arrived=False, has_moved=True, command_revision=7)
        actor.window.remaining = 85.
        actor.line.error = 4.
        actor.return_value = Drive()
        real_frame = self.game.frame

        def moving(state):
            if self.game.turns:
                self.game.live["interaction"]["usable"] = True
            return real_frame(state)

        self.game.frame = moving
        with patch("plans.silver_city.src.services.device_travel.RouteFollower", return_value=actor):
            frame = self.trip.walk(Mock(), self.action)
        self.assertFalse(frame["stationary"])
        self.assertIs(self.trip.sampler, self.game)
        actor.assert_called_once()
        turn, = self.game.turns
        self.assertTrue(turn.look_pitch or turn.look_yaw)
        self.assertEqual((turn.forward, turn.right, turn.revision), (0, 0, 7))
        self.trip.transfer(self.route, self.action, handoff=frame)
        self.assertEqual(self.game.sent, [("f", 1)])

    def test_stop_searching_as_soon_as_prompt_appears_off_axis(self):
        self.game.live["interaction"]["usable"] = False
        original = self.game.frame
        def appear(state):
            if self.game.turns:
                self.game.live["interaction"]["usable"] = True
            return original(state)
        self.game.frame = appear
        self.trip.transfer(self.route, self.action)
        self.assertEqual(len(self.game.turns), 1)
        self.assertEqual(self.game.sent, [("f", 1)])

    def test_wrong_device_duplicate_overlay_and_ambiguous_prompt_do_not_authorize_f(self):
        for changes in (dict(usable=False), dict(setup_id=30096), dict(runtime_id=123),
                        dict(kind="rapid_descent"), dict(selection="ambiguous"), dict(point_id=74)):
            s = world()
            s["interaction"].update(changes)
            self.assertIsNone(selection(s, self.action))
        for changes in (dict(busy=True), dict(blocked=True), dict(count=2), dict(hidden=True),
                        dict(matches=2), dict(up_event=False), dict(instance=327), dict(x=138000)):
            s = world()
            s["interaction"]["evidence"].update(changes)
            self.assertIsNone(selection(s, self.action))
        self.game.live["interaction"]["setup_id"] = 30096
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(err.exception.code, "device_unconfirmed")
        self.assertFalse(self.game.sent)

    def test_last_frame_and_route_revision_are_rechecked(self):
        for change in (lambda s:s["sample"].update(duplicate=True),
                       lambda s:s["interaction"].update(usable=False),
                       lambda s:s["sample"].update(generation=2),
                       lambda s:s["interaction"].update(selected_id=55),
                       lambda s:s["pose"].update(feet_xyz_cm=GOAL)):
            self.game.final_change = change
            with self.assertRaises(TargetRuntimeError):
                self.trip.transfer(self.route, self.action)
            self.assertFalse(self.game.sent)
        self.game.final_change = None
        self.game.age = 120
        with self.assertRaises(TargetRuntimeError) as stale:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(stale.exception.code, "device_stale")
        self.game.age = 6
        self.nav.locate.side_effect = lambda _: dict(**SCOPE, status="ok", route_revision=9)
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(err.exception.code, "device_route_changed")
        self.assertFalse(self.game.sent)

    def test_no_takeoff_never_repeats_f(self):
        self.game.flight = [world()] * 60
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(err.exception.code, "device_not_started")
        self.assertEqual(self.game.sent, [("f", 1)])

    def test_bad_floor_blocks_continuation(self):
        self.game.flight[-3:] = [world(ORIGIN)] * 3
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(err.exception.code, "device_landing_mismatch")
        self.assertEqual(self.game.sent, [("f", 1)])

    def test_no_replay_after_ambiguous_f(self):
        def lost(key, presses):
            self.game.sent.append((key,presses))
            raise TargetRuntimeError("input_result_unknown", "unknown")
        self.game.press_key = lost
        with self.assertRaisesRegex(TargetRuntimeError, "unknown"):
            self.trip.transfer(self.route,self.action)
        self.assertEqual(self.game.sent, [("f", 1)])
        self.assertEqual(self.trip.submitted, {FORECAST["link_id"]})

    def test_camera_timeout_reacquires_only_with_a_verified_release(self):
        original = self.game.drive_character
        self.game.live["interaction"]["usable"] = False
        def first_missed(*args, **kwargs):
            self.game.drive_character = original
            self.game.live["pose"]["yaw"] = 56.
            self.game.live["interaction"]["usable"] = True
            raise TargetRuntimeError("input_result_unknown", "look", dict(input_released=True, reason="timeout"))
        self.game.drive_character = first_missed
        self.trip.transfer(self.route, self.action)
        self.assertEqual(self.game.sent, [("f", 1)])

    def test_unconfirmed_release_does_not_resume_or_issue_f(self):
        self.game.live["interaction"]["usable"] = False
        self.game.drive_character = Mock(side_effect=TargetRuntimeError("drive_expired", "expired",
                                                                      dict(input_released=False)))
        with self.assertRaisesRegex(TargetRuntimeError, "expired"):
            self.trip.transfer(self.route, self.action)
        self.game.drive_character.assert_called_once()
        self.assertFalse(self.game.sent)

    def test_submillimetre_approach_has_no_height_profile_or_required_stride(self):
        end = self.action["trigger"]
        p = end["feet_cm"]
        first = dict(kind="walk", length_cm=.01, end=end, corners_cm=[[p[0]-.01,*p[1:]], p])
        route = dict(self.route, segments=[first, self.action, dict(kind="walk")])
        path, selected = first_leg(route, self.nav)
        self.assertFalse(path.heights_cm)
        self.assertEqual(selected, self.action)
        first.update(corridor=[123], corners_cm=[[*p[:2], p[2]+.003], p])
        self.assertEqual(len(first_leg(route, self.nav)[0].points_cm), 1)
        first["corners_cm"][0][2] += 250
        with self.assertRaises(ValueError):
            first_leg(route, self.nav)
        with self.assertRaisesRegex(ValueError, "stale"):
            first_leg(dict(route, rapid_ascent_revision="wrong"), self.nav)

    def test_full_trip_with_real_map_simulated_interruption_aim_f_and_tail(self):
        plan = DOCS.parents[1] / "plans/silver_city"
        path = Path(os.environ.get("GRAYBOX_NAV_SOURCE",
                                  plan / "data/extracted/pc-1.0.0.28/navigation-obstacles-v7"))
        if (not shutil.which("node") or not (plan / "map-viewer/node_modules/recast-navigation").is_dir()
                or not (path / "navigation-rapid-ascents.json").is_file()
                or json.loads((path / "navigation-index.json").read_bytes())["mesh_revision"] != SCOPE["mesh_revision"]):
            self.skipTest("Requires the local v7 rapid ascent survey and Node dependencies")
        with NavigationPlanner(path) as planner:
            events = []
            game = self.game
            game.live = world(FIELD["trials"][0]["start_cm"])
            trip = DeviceTravel(game, planner, check=lambda: None, devices=["SMRapidAscent"],
                                on_event=lambda e:events.append(e["stage"]))
            visited = []
            def walk(leg, action=None):
                visited.append(leg)
                if len(visited) == 1:
                    game.live = world(FIELD["trials"][1]["start_cm"])
                    raise TargetRuntimeError("drive_expired", "released", dict(input_released=True))
                if len(visited) == 2:
                    game.live = world()
                else:
                    game.flight = [world(leg.points_cm[-1]) for _ in range(4)]
            trip.walk = walk
            result = trip.run(FIELD["tail"]["goal_cm"], trial=dict(setup_id=30145))
            self.assertTrue(result["ok"])
            self.assertEqual(result["presses"], 1)
            self.assertEqual(result["surface"], FIELD["tail"]["surface"])
            self.assertEqual(game.sent, [("f", 1)])
            self.assertEqual(events.count("walk_interrupted"), 1)
            self.assertEqual(events.count("before_f"), 1)
            self.assertEqual(events.count("landed"), 1)
            self.assertEqual(len(visited), 3)
            self.assertLess(abs(visited[-1].points_cm[0][2]-GOAL[2]), .1)
            self.assertGreater(len(visited[0].heights_cm), 1)


class HookHandoffTests(TestCase):
    def setUp(self):
        self.ba, self.ab = json.loads((DOCS / "pc-linear-hook-30073.json").read_bytes())["runs"]
        self.game = FakeSession()
        self.nav, self.index = Mock(), Mock()
        self.nav.info = self.index.meta = SCOPE
        self.trip = DeviceTravel(self.game, self.nav, devices=["SMFP"], check=lambda: None, hook_map=self.index)
        self.route = dict(SCOPE, route_revision=8, segments=[dict(corridor=[6452374, 6452444])])
        self.nav.locate.side_effect = lambda p: dict(self.route, status="ok", requested_cm=p,
                                                     surface=6452374 if p[2] > 32600 else 6452491)
        self.nav.update.return_value = dict(status="airborne", pending_link=self.ba["link_id"])
        self.action = dict(kind="SMFP", link_id=self.ba["link_id"], device=self.ba["device"],
                           setup_id=30073, direction="B_to_A", aim_xyz_cm=self.ba["before"]["aim_cm"],
                           trigger=dict(feet_cm=self.ba["before"]["feet_cm"], radius_xy_cm=35, tolerance_z_cm=20),
                           to_surface=self.ba["actual_stop_surface"],
                           end=dict(feet_cm=self.ba["forecast"]["expected_feet_cm"],
                                    radius_xy_cm=35, tolerance_z_cm=20))
        self.game.live = world(self.ba["walk_before"]["start_cm"])
        self.game.live["interaction"] = deepcopy(self.ba["before"]["selected"])
        self.match = deepcopy(self.ba["map_match"])
        track = self.match["track"]
        track.update(from_b_cm=0, from_a_cm=track["length_cm"], attach_cm=track["b_cm"])
        self.game.live["interaction"]["evidence"].update(zip("xyz", map(round, track["b_cm"])))
        self.index.match.return_value = self.match

    def test_already_selected_exit_from_previous_landing_can_skip_walk_and_aim(self):
        self.assertFalse(at_trigger(self.game.live["pose"]["feet_xyz_cm"], self.action))
        self.assertTrue(self.trip._arrived(self.game.live, self.action, self.route))
        self.game.flight = [world(busy=True, grounded=False), *[world(self.ba["settled"]["feet_cm"])] * 3]
        self.trip.transfer(self.route, self.action)
        self.assertEqual(self.game.turns, [])
        self.assertEqual(self.game.sent, [("f", 1)])
        self.assertTrue(self.trip.transfers[0]["check"]["position_ok"])

    def test_no_shortcut_on_other_floor_corridor_or_direction(self):
        s = self.game.live
        self.assertFalse(self.trip._arrived(s, self.action, dict(segments=[dict(corridor=[6452444])])))
        self.assertIsNone(selection(world(self.ab["before"]["feet_cm"]), self.action, self.index))
        self.assertIsNone(selection(s, dict(self.action, direction="A_to_B"), self.index))
        self.assertIsNone(selection(s, dict(self.action, device="other"), self.index))
        for station in (None, -10, 600):
            self.match["track"]["from_b_cm"] = station
            self.assertIsNone(selection(s, self.action, self.index))
        self.assertFalse(self.game.sent)

    def test_prompt_moving_to_middle_before_submission_cancels_f(self):
        self.game.final_change = lambda _: self.match["track"].update(from_b_cm=800)
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(err.exception.code, "device_selection_changed")
        self.assertFalse(self.game.sent or self.game.turns)


class DescentTests(TestCase):
    def setUp(self):
        self.game = FakeSession()
        self.entry = DIRECT["activations"][-1]
        self.start, self.exit = self.entry["entry_cm"], self.entry["exit_cm"]
        self.game.live = world(self.start)
        self.game.live["interaction"] = deepcopy(DOWN["before"])
        self.game.live["pose"]["camera_xyz_cm"] = None  # no aiming geometry on the fast path
        self.game.flight = [world(self.start, busy=True, grounded=False),
                            world(self.exit, busy=True), *[world(self.exit)] * 3]
        origin = DOWN["forecast"]
        stop = DOWN["action"]["settled"]["feet_cm"]
        self.action = dict(kind="SMRapidDescent", setup_id=30138, template_id=241503001,
                           device=origin["device"], link_id=origin["link_id"],
                           aim_xyz_cm=DOWN["action"]["marker_cm"], trigger=dict(feet_cm=DOWN["trigger_cm"]),
                           observation=dict(forward_offset_cm=DOWN["stop_relative_cm"][0]),
                           configured_target_cm=origin["configured_target_cm"], from_surface=6759425,
                           to_surface=DOWN["actual_surface"], end=dict(feet_cm=stop, radius_xy_cm=35,
                                                                    tolerance_z_cm=20),
                           **{k: DOWN[k] for k in ("trigger_center_cm", "forward_xy", "trigger_extent_cm")})
        self.nav = Mock()
        self.nav.info = dict(SCOPE, rapid_descent_revision="survey")
        self.route = dict(self.nav.info, route_revision=8, status="ok")
        self.nav.update.return_value = dict(status="airborne", pending_link=origin["link_id"])
        self.nav.locate.side_effect = self.locate
        source = dict(instance_id=30138, interacting_object_id=241503001)
        link = dict(self.action, landing_cm=stop,
                    source_trigger=dict(source, xyz_cm=DOWN["trigger_center_cm"]),
                    source_landing=dict(source, xyz_cm=origin["configured_target_cm"]))
        self.nav.connections.return_value = dict(self.nav.info, status="ok", links=[link])
        self.trip = DeviceTravel(self.game, self.nav, check=lambda: None, devices=["SMRapidDescent"])

    def locate(self, p, **options):
        return dict(self.route, requested_cm=p, feet_cm=p,
                    surface=self.action["from_surface"] if p[2] > 34000 else self.action["to_surface"])

    def test_selected_descent_uses_lateral_entry_without_centering(self):
        self.trip.transfer(self.route, self.action)
        self.assertEqual(self.game.turns, [])
        self.assertEqual(self.game.sent, [("f", 1)])
        receipt, = self.trip.transfers
        self.assertEqual(receipt["activation"], "F")
        self.assertTrue(receipt["check"]["position_ok"])
        self.assertAlmostEqual(receipt["prediction"]["lateral_cm"], DIRECT["descent"]["stance_local_cm"][1])
        self.assertAlmostEqual(receipt["check"]["error_xy_cm"], .29, delta=.01)
        self.assertGreater(receipt["elapsed_ms"], receipt["first_ground_ms"])

    def test_moving_descent_projects_lateral_offset_on_last_frame(self):
        self.game.live["stationary"] = False
        self.game.live["velocity"] = dict(source="game", xy_cm_s=150.)
        self.game.final_change = lambda state: state["pose"].update(
            feet_xyz_cm=[self.start[0], self.start[1]+5, self.start[2]])
        handoff = self.trip.walk(GroundPath([DOWN["trigger_cm"]], 8), self.action)
        self.trip.transfer(self.route, self.action, handoff=handoff)
        self.assertEqual(self.game.sent, [("f", 1)])
        prediction = self.trip.transfers[0]["prediction"]
        self.assertAlmostEqual(prediction["lateral_cm"], DIRECT["descent"]["stance_local_cm"][1]
                               + 5 * self.action["forward_xy"][0])

    def test_auto_takeover_between_selection_and_last_frame_suppresses_f(self):
        self.game.live["stationary"] = False
        handoff = self.trip.walk(GroundPath([DOWN["trigger_cm"]], 8), self.action)
        self.game.final_change = lambda s:s["interaction"]["evidence"].update(busy=True)
        self.game.stream = lambda **kwargs: (self.game.frame(s) for s in self.game.flight)
        self.trip.transfer(self.route, self.action, handoff=handoff)
        self.assertFalse(self.game.sent or self.game.turns)
        self.assertEqual(self.trip.transfers[0]["activation"], "automatic")

    def test_wrong_direction_instance_side_or_elevation_cannot_release_f(self):
        s = self.game.live
        self.assertTrue(selection(s, self.action))
        for change in (dict(descent=False), dict(down_event=False), dict(up_event=True), dict(setup=30142),
                       dict(template=241503101), dict(z=33000), dict(x=140611)):
            altered = deepcopy(s)
            altered["interaction"]["evidence"].update(change)
            self.assertIsNone(selection(altered, self.action))
        for p in ([140620, 18923, 34280], [140520, 19300, 34280], self.exit):
            self.assertFalse(at_trigger(p, self.action))
        self.assertAlmostEqual(descent_coordinates(self.start, self.action)[0],
                               DIRECT["descent"]["stance_local_cm"][0])
        self.assertFalse(self.game.sent)

    def test_lateral_entry_requires_the_same_supported_exit(self):
        shifted = deepcopy(self.game.live)
        shifted["pose"]["feet_xyz_cm"][1] += 85
        self.assertTrue(forecast(shifted, self.action, self.nav))
        self.nav.locate.side_effect = lambda p, **kw: dict(self.locate(p), surface=1)
        self.assertIsNone(forecast(shifted, self.action, self.nav))

    def test_game_control_handoff_never_sends_f_and_waits_for_settling(self):
        busy = world(self.start, busy=True, grounded=False)
        busy["interaction"]["evidence"] = dict(busy=True)
        self.game.stream = lambda **kwargs: (self.game.frame(s) for s in self.game.flight)
        self.trip.transfer(self.route, self.action, handoff=busy)
        receipt, = self.trip.transfers
        self.assertEqual((receipt["activation"], receipt["presses"]), ("automatic", 0))
        self.assertTrue(receipt["check"]["position_ok"])
        self.assertFalse(self.game.sent or self.game.turns)

    def test_other_handoff_does_not_complete_a_descent(self):
        for evidence in (dict(setup=30142), dict(ascent=True), dict(spline=True)):
            busy = world(self.start, busy=True)
            busy["interaction"]["evidence"] = dict(evidence, busy=True)
            with self.assertRaises(TargetRuntimeError) as err:
                self.trip.transfer(self.route, self.action, handoff=busy)
            self.assertEqual(err.exception.code, "device_unexpected_handoff")
        self.assertFalse(self.game.sent or self.trip.submitted)

    def test_bounded_same_face_miss_is_preserved_not_counted_as_precise(self):
        self.action.pop("observation")
        self.action["end"]["feet_cm"] = DOWN["forecast"]["expected_feet_cm"]
        self.nav.connections.return_value["links"][0]["landing_cm"] = self.action["end"]["feet_cm"]
        self.trip.transfer(self.route, self.action)
        receipt, = self.trip.transfers
        self.assertTrue(receipt["relocated"])
        self.assertFalse(receipt["check"]["position_ok"])
        self.assertTrue(receipt["check"]["surface_ok"])

    def test_no_relocation_to_another_face_even_with_small_error(self):
        self.nav.locate.side_effect = lambda p, **kw: (dict(self.locate(p), surface=1) if p == self.exit
                                                         else self.locate(p))
        with self.assertRaises(TargetRuntimeError) as err:
            self.trip.transfer(self.route, self.action)
        self.assertEqual(err.exception.code, "device_landing_mismatch")
        self.assertFalse(self.trip.transfers[0]["relocated"])
        self.assertEqual(self.game.sent, [("f", 1)])

    def test_field_descent_stops_at_real_exit_or_preserves_receipt_after_tail_failure(self):
        plan = DOCS.parents[1] / "plans/silver_city"
        path = Path(os.environ.get("GRAYBOX_NAV_SOURCE",
                                  plan / "data/extracted/pc-1.0.0.28/navigation-obstacles-v7"))
        if (not shutil.which("node") or not (plan / "map-viewer/node_modules/recast-navigation").is_dir()
                or not (path / "navigation-rapid-descents.json").is_file()
                or json.loads((path / "navigation-index.json").read_bytes())["mesh_revision"] != DOWN["mesh_revision"]):
            self.skipTest("Requires the local v7 descent survey and Node dependencies")
        with NavigationPlanner(path) as planner:
            for tail in (None, DIRECT["last_walk"]["goal_cm"]):
                with self.subTest(tail=tail):
                    self.game.sent.clear()
                    trip = DeviceTravel(self.game, planner, check=lambda: None, devices=["SMRapidDescent"])
                    trip.walk = Mock(side_effect=TargetRuntimeError("navigation_no_stride", "short approach"))
                    if tail is None:
                        result = trip.run(None, trial=dict(setup_id=30138))
                        self.assertTrue(result["ok"])
                        self.assertEqual(result["target"]["requested_cm"], self.exit)
                        trip.walk.assert_not_called()
                    else:
                        with self.assertRaises(TargetRuntimeError) as err:
                            trip.run(tail, trial=dict(setup_id=30138))
                        self.assertEqual(err.exception.code, "navigation_no_stride")
                        self.assertEqual(err.exception.detail["submitted_link_ids"], [self.entry["link_id"]])
                        completed, = err.exception.detail["completed_transfers"]
                        self.assertEqual(completed["feet_cm"], self.exit)
                        self.assertTrue(completed["check"]["position_ok"])
                        trip.walk.assert_called_once()
                    self.assertEqual(self.game.turns, [])
                    self.assertEqual(self.game.sent, [("f", 1)])
                    self.assertEqual(trip.transfers[0]["check"], self.entry["measured_check"])
