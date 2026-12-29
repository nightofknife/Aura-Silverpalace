"""PC interaction reads and landing checks. No game connection or input."""
import json
import os
import struct
from copy import deepcopy
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import fastjsonschema
from click.testing import CliRunner

from plans.silver_city.reproduction.python.export_hook_index import _fixed_approach, _project_fixed
from plans.silver_city.src.services import motion_reader
from plans.silver_city.src.services.info_hook_backend import _build_pose_lua
from plans.silver_city.src.services.interaction_landing import check_landing, predict_fixed_landing, predict_landing
from plans.silver_city.src.services.interaction_map import HookMap
from plans.silver_city.src.services.interaction_state import parse_interaction, interaction_state
from plans.silver_city.src.services.motion_sampler import MotionSampler
from tools.silver_info import cli

ROOT = Path(__file__).resolve().parents[1]
FIELD = json.loads((ROOT / "docs/research/pc-interaction-ascent.json").read_bytes())
HOOKS = json.loads((ROOT / "docs/research/pc-interaction-hooks.json").read_bytes())
VALIDATE = fastjsonschema.compile(json.loads((ROOT / "docs/pre-design/movement-state.schema.json").read_bytes()))
PROBE = _build_pose_lua(list(motion_reader.FIELDS), motion=True, interaction=True)


def encode(raw):
    def value(v):
        if v is None:
            return "-"
        if type(v) is bool:
            return "t" if v else "f"
        return str(v)

    return "\t".join(["I", "1", *(k+"="+value(v) for k, v in raw.items()), "end"])


def pose_record(interaction, clock=12.5):
    return "\n".join((
        "P\tok\t-", "F\tcharacter_location\tok\t0\t0\t96\t-", "F\tfeet_location\tok\t0\t0\t0\t-",
        "F\tcharacter_rotation\tok\t0\t20\t0\t-", "F\tcamera_location\tok\t-250\t10\t200\t-",
        "F\tcamera_rotation\tok\t-10\t50\t0\t-", "M\tcenter\t0\t0\t96", "M\tvelocity\t0\t0\t0",
        "M\tgrounded\ttrue", "M\twalking\ttrue", "M\tpaused\tfalse", "M\tcursor_visible\tfalse",
        "M\tplayer_controlled\ttrue", "M\tlocal_pawn\ttrue", "M\thalf_height\t96",
        "M\tmove_ignored\tfalse", "M\tlook_ignored\tfalse", "M\tlevel\tSP_OW_Main",
        f"M\tclock_s\t{clock}", interaction,
    ))


def session_status():
    return dict(ok=True, pid=os.getpid(), generation=1, payload=dict(id="silver_city"))


def replay(raw):
    with patch.object(motion_reader.bridge_io, "exchange", side_effect=[
        session_status(), dict(ok=True, result=pose_record(encode(raw))),
    ]):
        return MotionSampler(motion_reader.MotionReader(os.getpid(), interaction=True)).sample()


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.raw = FIELD["before"]["evidence"].copy()
        self.none = FIELD["confirmed_empty"]["evidence"].copy()
        self.state = replay(self.raw)

    def test_ascent_and_withdrawal_are_reproducible(self):
        VALIDATE(self.state)
        self.assertEqual(self.state["interaction"], FIELD["before"])
        self.assertEqual(replay(self.none)["interaction"], FIELD["confirmed_empty"])
        obs = self.state["interaction"]
        self.assertEqual((obs["selected_id"], obs["setup_id"], obs["point_id"], obs["usable"]),
                         (344, 70004, 177, True))
        self.assertNotEqual(obs["selected_id"], obs["evidence"]["template"])

    def test_only_one_read_and_default_motion_stays_unchanged(self):
        self.assertNotIn("CurValidHookList", _build_pose_lua(["feet_location"], motion=True))
        self.assertLess(len(PROBE.encode()), 32000)
        for name in ("PopPending", "PopActivate", "PopInteracting", "RefreshSelection",
                     "SetNavigationPoint", "CallSpecialMoveAction", "OnUIActionExecute", "Simulate"):
            self.assertNotIn(name, PROBE)
        with patch.object(motion_reader.bridge_io, "exchange", side_effect=[
            session_status(), dict(ok=True, result=pose_record(encode(self.raw))),
        ]) as wire:
            sampler = MotionSampler(motion_reader.MotionReader(os.getpid(), interaction=True))
            sampler.sample()
        self.assertEqual(wire.call_count, 2)
        self.assertEqual(wire.call_args_list[0].args[1], b"STATUS\n")
        self.assertEqual(wire.call_args_list[1].args[1], ("E 250 "+PROBE+"\n").encode())
        self.assertTrue(all(not c.kwargs["mutating"] for c in wire.call_args_list))
        with self.assertRaises(ValueError):
            _build_pose_lua([], interaction=True)

    def test_no_old_target_on_duplicate_clock_pause_missing_or_service_change(self):
        record = pose_record(encode(self.raw))
        with patch.object(motion_reader.bridge_io, "exchange", side_effect=[
            session_status(), dict(ok=True, result=record), dict(ok=True, result=record),
            dict(ok=True, result=pose_record("I\terror", 12.55)),
            dict(ok=True, result=pose_record(encode(self.raw), 12.60), generation=2),
        ]):
            # Advance wall time independently of the duplicated game clock, even on coarse Windows timers.
            stream = MotionSampler(motion_reader.MotionReader(os.getpid(), interaction=True),
                                   clock=count(0, .001).__next__)
            self.assertTrue(stream.sample()["interaction"]["usable"])
            for reason in ("stale", "interaction_read_failed", "motion_target_changed"):
                s = stream.sample()
                VALIDATE(s)
                self.assertEqual(s["interaction"]["reason"], reason)
                self.assertIsNone(s["interaction"]["selected_id"])
                self.assertIsNone(s["interaction"]["usable"])
                if reason == "interaction_read_failed":
                    self.assertIsNotNone(s["pose"])
        for key, value in (("read_ms", 151), ("source", "mock"), ("reset", "resume"), ("game_time_s", None)):
            s = deepcopy(self.state)
            s["sample"][key] = value
            self.assertIsNone(interaction_state(s, self.raw)["usable"])
        s = deepcopy(self.state)
        s["control"]["context"] = "unknown"
        self.assertIsNone(interaction_state(s, self.raw)["selected_id"])

    def test_late_latest_cannot_expose_a_valid_target(self):
        stream = MotionSampler(motion_reader.MotionReader(os.getpid(), interaction=True), clock=lambda: 1.)
        stream._recent.append((.820, self.state))
        self.assertIsNone(stream.latest())
        self.assertIsNone(stream.latest(500)["interaction"]["usable"])

    def test_bad_records_do_not_turn_into_permission(self):
        text = encode(self.raw)
        for record in (None, "", text[:-1], text+"\n"+text, text.replace("state=2", "state=t"),
                       text.replace("count=1", "count=0"), text.replace("tick=t", "x=1"),
                       text.replace("listed=t", "listed=1"), text.replace("unique=177", "unique=1.5"),
                       text.replace("runtime=344", "runtime=9223372036854775808")):
            self.assertIsNone(parse_interaction(record))
        self.assertEqual(parse_interaction(text), self.raw)

    def test_no_selection_inference_from_an_unmatched_point(self):
        for changed in (dict(matches=2), dict(matches=-1), dict(matches=0), dict(created=False),
                        dict(up_event=False), dict(tick=False), dict(instance=345), dict(state=4),
                        dict(ready=False, normal=False), dict(runtime=None), dict(listed=False),
                        dict(count=2, unique=None), dict(descent=True), dict(hidden=True)):
            obs = interaction_state(self.state, {**self.raw, **changed})
            self.assertIsNot(obs["usable"], True, changed)
        raw = dict(self.none, count=1, unique=105, has=True, listed=True, state=2)
        obs = interaction_state(self.state, raw)
        self.assertEqual(obs["selection"], "unique_valid")
        self.assertIsNone(obs["selected_id"])
        self.assertEqual(obs["candidate_id"], 105)
        self.assertTrue(obs["candidate_usable"])
        raw.update(current=105)
        direct = interaction_state(self.state, raw)
        self.assertEqual((direct["selected_id"], direct["usable"]), (105, True))
        self.assertEqual(direct["id_type"], "move_point")
        self.assertFalse(interaction_state(self.state, dict(raw, busy=True))["usable"])

    def test_menu_identity_and_availability_are_separate(self):
        selected = dict(self.none, instance=12, rows=1, leaving=False, shown=True, bound=True)
        self.assertEqual(interaction_state(self.state, selected)["selected_id"], 12)
        self.assertTrue(interaction_state(self.state, selected)["usable"])
        self.assertFalse(interaction_state(self.state, dict(selected, leaving=True))["usable"])
        for diff in (dict(bound=False), dict(shown=False), dict(rows=2), dict(rows=-1)):
            self.assertIsNone(interaction_state(self.state, {**selected, **diff})["usable"])

    def test_motion_control_entry_is_not_evidence_of_special_move_completion(self):
        self.assertTrue(self.state["control"]["can_move"])
        current = interaction_state(self.state, dict(self.none, busy=True))
        self.assertEqual(current["reason"], "special_move_active")
        self.assertIsNone(current["selected_id"])
        self.assertFalse(current["usable"])
        self.state["control"]["can_move"] = False
        self.assertIsNone(interaction_state(self.state, self.raw)["usable"])
        one = dict(self.none, count=1, unique=177, state=2, has=True, listed=True)
        self.assertIsNone(interaction_state(self.state, one)["candidate_usable"])

    def test_interaction_cli_replays_real_wire_without_keys(self):
        with patch.object(motion_reader.bridge_io, "exchange", side_effect=[
            session_status(), dict(ok=True, result=pose_record(encode(self.raw))),
        ]):
            run = CliRunner().invoke(cli, ["--pid", str(os.getpid()), "interaction"])
        self.assertEqual(run.exit_code, 0, run.output)
        self.assertEqual(json.loads(run.output)["selected_id"], 344)
        self.assertEqual(CliRunner().invoke(cli, ["interaction", "--duration-ms", "300", "--follow"]).exit_code, 2)
        for args in (["interaction"], ["motion", "--duration-ms", "100", "--interaction"]):
            run = CliRunner().invoke(cli, ["--backend", "mock", *args])
            output = json.loads(run.output)
            value = output["latest"]["interaction"] if "latest" in output else output
            self.assertIsNone(value["usable"])
            self.assertIsNone(value["selected_id"])


class HookFocusTests(unittest.TestCase):
    def setUp(self):
        self.fixed = HOOKS["fixed_hook"]["observed"]
        self.spline = HOOKS["spline_hook"]["observed"]
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "points.json"
        self.data = dict(schema="silver_hook_map.v1", map_id="SP_OW_Main", map_version="test",
                         mesh_revision="test", source_bundle="sample", entries={
                             "special:100001002006:10178": dict(kind="hook", points_cm=[[79032.26, 79891.72, 36622.29]]),
                             "special:100001002006:10179": dict(kind="spline_hook", points_cm=[
                                 [78849, 80549, 36659], [78852, 80630, 36659],
                             ]),
                         })
        self.path.write_text(json.dumps(self.data), "utf8")

    def test_two_prompt_types_empty_and_return_while_native_action_getter_is_idle(self):
        index = HookMap(self.path)
        for sample, device in ((self.spline, 10179), (self.fixed, 10178), (FIELD["confirmed_empty"], None),
                               (self.spline, 10179)):
            self.assertEqual(sample["evidence"]["current"], -1)
            state = replay(sample["evidence"])
            self.assertEqual(state["interaction"], sample)
            self.assertEqual((index.match(state) or {}).get("setup_id"), device)
            self.assertIsNone(sample["setup_id"])
            VALIDATE(state)
        sliding = replay(dict(self.spline["evidence"], x=78851, y=80599))
        match = index.match(sliding)
        self.assertEqual(match["setup_id"], 10179)
        track = match["track"]
        self.assertAlmostEqual(track["fraction"], 50 / 81, delta=.001)
        self.assertAlmostEqual(track["from_a_cm"]+track["from_b_cm"], track["length_cm"], delta=.002)
        self.assertIsNone(track["travel_direction"])
        self.assertEqual(index.track_points(match), ((78849, 80549, 36659), (78852, 80630, 36659)))
        self.assertIsNone(index.track_points(dict(match, mesh_revision="other")))
        self.assertIsNone(index.track_points(dict(match, map_id="other")))
        self.assertIsNone(index.track_points(index.match(replay(self.fixed["evidence"]))))
        self.assertNotIn("track", index.match(replay(self.fixed["evidence"])))
        self.assertEqual(sliding["interaction"]["selected_id"], 187)
        self.assertIsNone(index.match(replay(dict(self.spline["evidence"], x=78860))))

    def test_fixed_prediction_uses_destination_not_marker_and_requires_current_permission(self):
        state = replay(self.fixed["evidence"])
        key = "special:100001002006:10178"
        entry = self.data["entries"][key]
        self.assertIsNone(predict_fixed_landing(state, HookMap(self.path)))  # legacy marker-only index
        target = [79290.400076, 79869.524304, 36505.503157]
        expected = [79290.39917, 79869.525146, 36513.827515]
        fixed = dict(hook_type=2, configured_target_cm=target)
        nav = {k: self.data[k] for k in ("map_id", "map_version", "mesh_revision")}
        planner = Mock()
        planner.locate.return_value = dict(**nav, status="ok", surface=5526673, feet_cm=expected)
        _project_fixed(fixed, planner, nav)
        planner.locate.assert_called_once_with(target, snap_xy_cm=.5, snap_z_cm=45)
        entry["fixed"] = fixed
        self.path.write_text(json.dumps(self.data), "utf8")
        index = HookMap(self.path)
        f = predict_fixed_landing(state, index)
        self.assertTrue(f["prediction_only"])
        self.assertEqual((f["device"], f["setup_id"], f["point_id"]), (key, 10178, 186))
        self.assertEqual(f["aim_xyz_cm"], entry["points_cm"][0])
        self.assertEqual(f["expected_feet_cm"], expected)
        self.assertEqual(f["configured_target_cm"], target)
        f["expected_feet_cm"][0] = -1
        self.assertEqual(index.match(state)["fixed"]["expected_feet_cm"], expected)
        self.assertIsNone(predict_fixed_landing(replay(self.spline["evidence"]), index))
        for fields in (dict(usable=False), dict(usable=None), dict(point_id=185),
                       dict(selection="ambiguous"), dict(evidence=dict(self.fixed["evidence"], busy=True))):
            item = dict(state["interaction"], **fields)
            self.assertIsNone(predict_fixed_landing(dict(state, interaction=item), index))
        self.assertIsNone(predict_fixed_landing(dict(state, sample=dict(state["sample"], duplicate=True)), index))
        self.assertIsNone(predict_fixed_landing(dict(state, world=dict(map_id="elsewhere")), index))
        self.assertIsNone(predict_fixed_landing(dict(state, quality="invalid"), index))
        self.assertIsNone(predict_fixed_landing(dict(state, sample=dict(state["sample"], read_ms=151)), index))

    def test_fixed_sector_export_rejects_short_vectors_and_invalid_optional_distance(self):
        def sector(*args):
            return Mock(nodes=("StructProperty", "Vector4"), data=struct.pack("<4d", *args))

        values = dict(SMHook_ValidSteradian1=sector(300, 0, 0, 6.283185),
                      SMHook_ValidSteradian2=sector(0, 0, 0, 0))
        self.assertEqual(_fixed_approach(values), dict(sectors=[(300, 0, 0, 6.283185)], check_distance_cm=None))
        limit = Mock(nodes=("OptionalProperty", "FloatProperty"), data=struct.pack("<If", 1, 1500))
        values["SMHook_ValidCheckDistance"] = limit
        self.assertEqual(_fixed_approach(values)["check_distance_cm"], 1500)
        limit.data = struct.pack("<If", 1, float("nan"))
        with self.assertRaises(ValueError):
            _fixed_approach(values)
        limit.data = bytes(4)
        values["SMHook_ValidSteradian1"].data = bytes(24)
        with self.assertRaises(ValueError):
            _fixed_approach(values)

    def test_type3_compensates_from_current_feet_and_never_modifies_the_index(self):
        state = replay(self.fixed["evidence"])
        key = "special:100001002006:10178"
        self.data["entries"][key]["fixed"] = dict(hook_type=3, configured_target_cm=[300, 400, 230],
            status="projected", expected_surface=43, expected_feet_cm=[300, 400, 234])
        self.path.write_text(json.dumps(self.data), "utf8")
        index = HookMap(self.path)
        for origin, expected in (([0, 0, 0], [322.8, 430.4, 234]), ([300, 700, 25], [300, 362, 234])):
            state["pose"]["feet_xyz_cm"] = origin
            result = predict_fixed_landing(state, index)
            self.assertEqual(result["expected_feet_cm"], expected)
            self.assertEqual(result["base_feet_cm"], [300, 400, 234])
            self.assertEqual(result["offset_cm"], 38)
            self.assertEqual(result["surface_basis"], "base_projection")
        self.assertEqual(index.match(state)["fixed"]["expected_feet_cm"], [300, 400, 234])
        planner = Mock()
        planner.fixed_landing.return_value = {"status": "unsupported_offset"}
        self.assertIsNone(predict_fixed_landing(state, index, planner=planner))
        for origin in (None, [300, 400, -300], [1, 2, float("nan")]):
            state["pose"]["feet_xyz_cm"] = origin
            self.assertIsNone(predict_fixed_landing(state, index))

    def test_ambiguous_or_remote_floor_keeps_fixed_id_but_no_forecast(self):
        state = replay(self.fixed["evidence"])
        key = "special:100001002006:10178"
        nav = {k: self.data[k] for k in ("map_id", "map_version", "mesh_revision")}
        for code, column, result in [("surface_ambiguous", None, "surface_ambiguous"),
                                     ("outside_coverage", "outside_coverage", "no_surface"),
                                     ("outside_coverage", "ok", "height_unresolved")]:
            item = dict(hook_type=0, configured_target_cm=[79032, 79892, 36382])
            planner = Mock()
            planner.locate.return_value = dict(**nav, status=code)
            planner.surfaces.return_value = dict(**nav, status=column, candidates=[{"feet_cm": [79032, 79892, 32000]}])
            _project_fixed(item, planner, nav)
            self.data["entries"][key]["fixed"] = item
            self.path.write_text(json.dumps(self.data), "utf8")
            index = HookMap(self.path)
            self.assertEqual(index.match(state)["fixed"]["status"], result)
            self.assertIsNone(predict_fixed_landing(state, index))
            self.assertTrue(state["interaction"]["usable"])
        planner.locate.return_value["mesh_revision"] = "stale"
        with self.assertRaises(ValueError):
            _project_fixed(item, planner, nav)

    def test_fixed_index_rejects_wrong_height_and_conflicting_geometry(self):
        good = dict(hook_type=2, configured_target_cm=[100,200,300], status="projected",
                    expected_surface=42, expected_feet_cm=[100,200,302])
        for change in (dict(expected_feet_cm=[100,200,0]), dict(expected_feet_cm=[120,200,300]),
                       dict(expected_surface=True), dict(status="no_surface"), dict(hook_type=-1)):
            self.data["entries"]["special:100001002006:10178"]["fixed"] = dict(good, **change)
            self.path.write_text(json.dumps(self.data), "utf8")
            with self.assertRaises(ValueError):
                HookMap(self.path)
        self.data["entries"]["special:100001002006:10178"]["fixed"] = good
        self.data["entries"]["special:100001002006:10179"]["fixed"] = good
        self.path.write_text(json.dumps(self.data), "utf8")
        with self.assertRaises(ValueError):
            HookMap(self.path)

    def test_linear_hook_can_be_selected_all_along_a_bent_path(self):
        points = [[0, 0, 0], [80, 0, 0], [80, 60, 0], [80, 60, 60]]
        self.data["entries"]["special:100001002006:10179"]["points_cm"] = points
        self.path.write_text(json.dumps(self.data), "utf8")
        index = HookMap(self.path)
        for xyz, offset in [((0, 0, 0), 0), ((40, 0, 0), 40), ((80, 0, 0), 80),
                            ((80, 50, 0), 130), ((80, 60, 36), 176), ((80, 60, 60), 200)]:
            x, y, z = xyz
            state = replay(dict(self.spline["evidence"], x=x, y=y, z=z))
            match = index.match(state)
            self.assertEqual(match["setup_id"], 10179)
            self.assertEqual(match["track"]["from_a_cm"], offset)
            self.assertEqual(match["track"]["from_b_cm"], 200-offset)
            self.assertEqual(match["track"]["fraction"], offset/200)
            self.assertIsNone(match["track"]["travel_direction"])
        self.assertIsNone(index.match(replay(dict(self.spline["evidence"], x=40, y=30, z=30))))

    def test_crossing_within_one_path_does_not_guess_progress(self):
        points = [[-25, -25, 0], [25, 25, 0], [-25, 25, 0], [25, -25, 0]]
        self.data["entries"]["special:100001002006:10179"]["points_cm"] = points
        self.path.write_text(json.dumps(self.data), "utf8")
        obs = replay(dict(self.spline["evidence"], x=0, y=0, z=0))
        match = HookMap(self.path).match(obs)
        self.assertEqual(match["setup_id"], 10179)
        self.assertIsNone(match["track"]["fraction"])
        self.assertIsNone(match["track"]["attach_cm"])

    def test_incomplete_wrong_or_conflicting_sources_do_not_confirm(self):
        raw = self.fixed["evidence"]
        for diff in (dict(state=3), dict(listed=False), dict(has=False), dict(count=2, unique=None),
                     dict(current=187), dict(instance=123, rows=0), dict(busy=True), dict(hidden=None),
                     dict(tick=False), dict(blocked=True), dict(x=None), dict(ui_type=5), dict(spline=True)):
            obs = replay(dict(raw, **diff))["interaction"]
            self.assertIsNot(obs["usable"], True, diff)

    def test_static_match_is_optional_and_never_chooses_between_overlapping_paths(self):
        self.data["entries"]["special:100001002006:10200"] = self.data["entries"]["special:100001002006:10179"]
        self.path.write_text(json.dumps(self.data), "utf8")
        state = replay(self.spline["evidence"])
        self.assertIsNone(HookMap(self.path).match(state))
        self.assertTrue(state["interaction"]["usable"])
        self.assertEqual(state["interaction"]["selected_id"], 187)
        with patch.object(motion_reader.bridge_io, "exchange", side_effect=[
            session_status(), dict(ok=True, result=pose_record(encode(self.fixed["evidence"]))),
        ]):
            result = CliRunner().invoke(cli, ["--pid", str(os.getpid()), "interaction",
                                              "--hook-map", str(self.path)])
        self.assertEqual(result.exit_code, 0, result.output)
        out = json.loads(result.output)
        self.assertEqual((out["selected_id"], out["map_match"]["setup_id"]), (186, 10178))


class LandingTests(unittest.TestCase):
    def setUp(self):
        self.state = replay(FIELD["before"]["evidence"])
        f = FIELD["forecast"]
        trigger = [74526.13, 72937.08, 33024.35]
        metadata = dict(instance_id=f["setup_id"], interacting_object_id=241503101)
        self.link = dict(kind="SMRapidAscent", link_id=f["link_id"], to_surface=f["expected_surface"],
                         source_trigger=dict(**metadata, xyz_cm=trigger),
                         source_landing=dict(**metadata, xyz_cm=f["configured_target_cm"]),
                         landing_cm=f["expected_feet_cm"], verified=False)
        self.area = dict(status="ok", map_version=f["map_version"], mesh_revision=f["mesh_revision"],
                         map_id=f["map_id"], links=[self.link])
        self.prediction = predict_landing(self.state, self.area)

    def test_projected_foot_height_not_the_airborne_target(self):
        self.assertEqual(self.prediction, FIELD["forecast"])
        s = replay(FIELD["confirmed_empty"]["evidence"])
        for phase in ("first_busy", "suspended", "fall", "first_grounded", "settled", "last"):
            measured = FIELD["action"][phase]
            s["pose"]["feet_xyz_cm"] = measured["feet_cm"]
            s["support"]["grounded"] = measured["grounded"]
            s["stationary"] = measured["stationary"]
            s["interaction"]["evidence"]["busy"] = measured["special"]
            s["quality"] = "ready"
            loc = dict(self.area, requested_cm=measured["feet_cm"], surface=self.link["to_surface"])
            result = check_landing(self.prediction, s, loc)
            if phase in ("settled", "last"):
                self.assertTrue(result["position_ok"])
                self.assertFalse(check_landing(self.prediction, s, dict(loc, surface=5642388))["position_ok"])
                self.assertIsNone(check_landing(self.prediction, s, dict(loc, mesh_revision="other")))
            else:
                self.assertIsNone(result)
        self.assertEqual(result, FIELD["predicted_floor_error"])

    def test_mismatch_and_ambiguous_links_are_not_resolved_by_distance(self):
        for change in (dict(links=[]), dict(links=[self.link, self.link]), dict(map_id="other"),
                       dict(status="coverage_unknown"), dict(mesh_revision=None)):
            self.assertIsNone(predict_landing(self.state, {**self.area, **change}))
        for change in (dict(setup_id=70005), dict(usable=None), dict(selection="none")):
            s = dict(self.state, interaction=dict(self.state["interaction"], **change))
            self.assertIsNone(predict_landing(s, self.area))
        self.state["interaction"]["evidence"]["x"] += 300
        self.assertIsNone(predict_landing(self.state, self.area))


try:
    from lupa.lua54 import LuaRuntime
except ImportError:
    LuaRuntime = None


@unittest.skipUnless(LuaRuntime, "Optional Lua 5.4 execution check needs lupa")
class ProbeTests(unittest.TestCase):
    """Execute the actual flattened probe against stand-ins for read-only game tables."""

    def setUp(self):
        self.rt = LuaRuntime()
        self.rt.execute((ROOT / "tests/fixtures/silver_interaction.lua").read_text("utf8"))
        self.state = replay(FIELD["before"]["evidence"])

    def read(self, setup=""):
        self.rt.execute(setup)
        raw = parse_interaction(self.rt.execute(PROBE))
        self.assertIsNotNone(raw)
        return interaction_state(self.state, raw)

    def test_only_matching_valid_event_links_different_id_spaces(self):
        actual = self.read()
        self.assertEqual((actual["selected_id"], actual["setup_id"], actual["point_id"]), (344, 70004, 177))
        self.assertTrue(actual["usable"])
        self.assertIsNone(self.read("mgr.InteractingObjects[70005].LogicEvent=10")["selected_id"])
        self.assertIsNone(self.read("mgr.InteractingObjects[70005].LogicEvent=0; dev.LogicEvent=0")["usable"])
        self.assertEqual(self.read("h.CurValidHookList={}; h.bHasValidHook=false")["selection"], "none")

    def test_single_hook_double_hook_and_optional_getter(self):
        one = self.read("info.CustomData.UIType=0; sm.GetCurrentHookID=function() return 177 end")
        self.assertEqual((one["selected_id"], one["kind"], one["usable"]), (177, "hook", True))
        self.assertIsNone(self.read("h.CurValidHookList={[178]=1}")["selected_id"])
        self.assertEqual(self.read("sm.GetCurrentHookID=nil; h.CurValidHookList[177]=1")["selection"], "ambiguous")
        self.assertIsNone(self.read("modules.CommonUISubModule=nil")["usable"])

    def test_idle_getter_uses_valid_typed_prompt_and_clears_on_deselection(self):
        for ui_type, kind in [(0, "hook"), (3, "spline_hook")]:
            observed = self.read(f"info.CustomData.UIType={ui_type}")
            self.assertEqual((observed["kind"], observed["selected_id"], observed["usable"]),
                             (kind, 177, True))
        self.assertEqual(self.read("h.CurValidHookList={} h.bHasValidHook=false")["selection"], "none")

    def test_selected_menu_entry_needs_its_own_current_binding(self):
        selection = self.read("""
            h.CurValidHookList={}; h.bHasValidHook=false
            menu.NowSelectedInstanceID = 17
            menu.HandleMap[4] = 1
            menu.ShowDataList[1] = {InstanceID=17, HandleID=4, State=2}
            menu.UIActionTable[17] = {[4]={InstanceID=17, ActionID=4, callback=function()
                error('read may not click') end, luaobject={}}}
        """)
        self.assertEqual((selection["selected_id"], selection["usable"]), (17, True))
        self.assertIsNone(self.read("menu.HandleMap[4]=5")["usable"])
        self.assertFalse(self.read("menu.ShowDataList[1].State=3")["usable"])
