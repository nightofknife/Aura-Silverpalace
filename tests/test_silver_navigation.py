"""Independent navigation tests. No client, bridge or input controller is required."""
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from plans.silver_city.src.services.interaction_landing import check_landing, predict_fixed_landing
from plans.silver_city.src.services.interaction_map import HookMap
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION, NavigationPlanner

PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"
VIEWER = PLAN / "map-viewer"
DATA = Path(os.environ.get("GRAYBOX_NAV_SOURCE", DEFAULT_PC_NAVIGATION))
HAS_NODE = bool(shutil.which("node") and (VIEWER / "node_modules/recast-navigation").is_dir())
FIELD_MESH = "050cf0d463106a76454c5a264c6062d62edad436c4b11eecd0a1c3960e4fe8a7"

# The compressed V9 distribution omits the local bake's navigation-examples.json.
# Retain the same four requests, without checking in the generated routes.
V9_REQUESTS = {
    "street": ([186149.52392578125, 57950.69580078125, 32374.252319335938],
               [188076.85546875, 22498.02703857422, 32144.000244140625]),
    "levels": ([48078.25012207031, 86903.62548828125, 32823.01330566406],
               [48078.25012207031, 86903.62548828125, 33818.99719238281]),
    "long": ([20953.60107421875, 121803.52783203125, 33354.85534667969],
             [120573.5107421875, 102825.3662109375, 32435.99853515625]),
    "island": ([186149.52392578125, 57950.69580078125, 32374.252319335938],
               [184557.60498046875, -63902.96630859375, 34532.99865722656]),
}


@unittest.skipUnless(HAS_NODE, "Install map-viewer dependencies for Recast tests")
class TestSyntheticNavigation(unittest.TestCase):
    def test_synthetic_mesh(self):
        subprocess.run(
            ["node", "--test", *(str(VIEWER / "test" / name) for name in (
                "silver_navigation.test.mjs", "recast_tiles.test.mjs", "stable_navigation.test.mjs",
                "pc_obstacle_contacts.test.mjs", "spline_hooks.test.mjs", "fixed_hooks.test.mjs",
                "time_navigation.test.mjs",
            ))],
            check=True, timeout=60,
        )


@unittest.skipUnless(HAS_NODE, "Install map-viewer dependencies for Recast tests")
class TestPCNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        examples = DATA / "navigation-examples.json"
        if examples.is_file():
            cls.examples = json.loads(examples.read_text(encoding="utf-8"))
        else:
            cls.examples = {key: dict(request=dict(feet_cm=a, goal_cm=b)) for key, (a, b) in V9_REQUESTS.items()}
        cls.nav = NavigationPlanner(DATA)
        cls.addClassCleanup(cls.nav.close)

    def test_stable_street_with_confirmed_contact_regressions(self):
        if self.nav.info.get("default_route_style") != "stable" or self.nav.info["map_version"] != "1.0.0.28":
            self.skipTest("Requires the corrected PC 1.0.0.28 navigation data")
        start = [172797.200867, 36458.822845, 32124.766433]
        goal = [175957.856835, 42939.127919, 32124.766433]
        stable = self.nav.plan(start, goal, grounded=True, capabilities=[])
        self.assertEqual(stable["status"], "ok")
        self.assertEqual(stable["route_style"], "stable")
        segment, = stable["segments"]
        self.assertGreater(segment["planned_stability"]["minimum_margin_cm"], 250)
        self.assertLess(segment["planned_stability"]["max_turn_degrees"], 45)
        self.assertEqual(segment["corners_cm"][-1], stable["target"]["feet_cm"])
        short = self.nav.plan(start, goal, route_style="short")
        self.assertLess(short["segments"][0]["length_cm"], segment["length_cm"])
        self.assertLess(segment["length_cm"], 1.15 * short["segments"][0]["length_cm"])
        for x, y in ((173203.424, 40378.030), (172941.738, 41190.188)):
            inside = self.nav.locate([x, y + 110, 32121.15])
            self.assertEqual(inside["status"], "outside_coverage")

    def test_scope_and_revision(self):
        request = self.examples["street"]["request"]
        for field in ("map_id", "map_version", "mesh_revision"):
            self.assertEqual(self.nav.plan(**request, **{field: "different"})["status"], field + "_mismatch")
        route = self.nav.plan(**request, visit_id="one")
        self.assertEqual(route["mesh_revision"], self.nav.info["mesh_revision"])
        self.assertIsNone(route["instance_id"])
        args = (route["route_revision"], request["feet_cm"])
        self.assertEqual(self.nav.update(*args, grounded=False)["status"], "airborne")
        self.assertEqual(self.nav.update(*args, grounded=True, visit_id="two")["status"], "relocalize")
        self.assertEqual(self.nav.update(*args, grounded=True)["status"], "discard_stale")

    def test_pc_rail_opening_and_detail_step(self):
        index = json.loads((DATA / "navigation-index.json").read_text(encoding="utf-8"))
        if index.get("stable_path_revision", 1) < 2 or index["map_version"] != "1.0.0.28":
            self.skipTest("Requires the PC destructible layer with stable path revision 2")
        origin = [166854.15528237534, 23929.332687192746, 32113.827514648438]
        end = [169730.18713230445, 26191.02456160027, 32113.827514648438]
        for a, b in ((origin, end), (end, origin)):
            route = self.nav.plan(a, b, grounded=True, capabilities=[])
            self.assertEqual(route["status"], "ok")
            walk, = route["segments"]
            self.assertGreater(walk["planned_stability"]["minimum_margin_cm"], 200)
            self.assertLess(walk["planned_stability"]["max_turn_degrees"], 35)
            line = walk["corners_cm"]
            crossings = [p[0] + (25238-p[1])*(q[0]-p[0])/(q[1]-p[1])
                         for p, q in zip(line, line[1:]) if min(p[1], q[1]) <= 25238 < max(p[1], q[1])]
            self.assertEqual(len(crossings), 1)
            self.assertLess(abs(crossings[0] - 169850.55), 35)
        # A steep detail triangle on a long staircase had a 53 cm
        # height jump within 20 cm, despite a connected polygon chain.
        route = self.nav.plan([88920.184, 83670.361, 32093.826], [110426.599, 105352.527, 32633.826],
                              grounded=True, capabilities=[])
        self.assertEqual(route["status"], "ok")
        walk, = route["segments"]
        self.assertNotIn("5379262>5380381", [e["id"] for e in walk["shared_edges"]])

    def test_actual_corridors(self):
        for kind in ("street", "levels", "long"):
            request = self.examples[kind]["request"]
            route = self.nav.plan(**request)
            self.assertEqual(route["status"], "ok")
            self.assertFalse(route["coverage_complete"])
            walk, = route["segments"]
            self.assertEqual(walk["corridor"], [p["surface"] for p in walk["polygons"]])
            self.assertEqual(len(walk["shared_edges"]), len(walk["corridor"]) - 1)
            if kind == "levels":
                self.assertEqual(request["feet_cm"][:2], request["goal_cm"][:2])
                self.assertNotEqual(route["start"]["surface"], route["target"]["surface"])
                layers = self.nav.surfaces(request["feet_cm"])["candidates"]
                refs = {p["surface"] for p in layers}
                self.assertTrue({route["start"]["surface"], route["target"]["surface"]} <= refs)
            sample = self.nav.update(route["route_revision"], request["feet_cm"], grounded=True, compact=True)
            self.assertTrue(sample["compact"])
            self.assertNotIn("polygons", sample["segments"][0])
            self.assertEqual(sample["segments"][0]["corridor"], walk["corridor"])
            self.assertEqual(self.nav.probe(route["route_revision"], request["feet_cm"])["status"], "ok")
        self.assertEqual(self.nav.plan(**self.examples["island"]["request"])["status"], "coverage_unknown")

    def test_region_and_connections(self):
        location = self.nav.locate(self.examples["street"]["request"]["feet_cm"])
        region = self.nav.region(location["surface"])
        self.assertIn(location["surface"], [face["surface"] for face in region["faces"]])
        entrances = self.nav.connections(location["surface"])
        self.assertEqual(region["region"], entrances["region"])
        self.assertTrue(all(e["entrance"] for e in entrances["entrances"]))
        self.assertFalse(any(link["verified"] for link in entrances["links"]))
        self.assertEqual(self.nav.connections(-1)["status"], "unknown_surface")

    @unittest.skipUnless((DATA / "navigation-fixed-hooks.json").is_file(), "Build the PC type 3 hook survey first")
    def test_fixed_catalog_matches_type3_sources_and_reprojects_compensated_surface(self):
        survey = self.nav.fixed_hooks()
        self.assertEqual(survey["status"], "ok")
        self.assertEqual(self.nav.fixed_hooks(0)["status"], "invalid_request")
        self.assertEqual(self.nav.fixed_hooks(9999999)["status"], "unknown_connection")
        self.assertEqual(len(survey["links"]), self.nav.info["fixed_hook_links"])
        self.assertEqual(len(survey["unplaced"]), self.nav.info["unplaced_fixed_hooks"])
        entries = survey["links"] + survey["unplaced"]
        self.assertEqual(len({r["link_id"] for r in entries}), len(entries))
        sources = json.loads((DATA / "movement-links.json").read_bytes())["unverified_candidates"]
        types = {3}
        if DATA == DEFAULT_PC_NAVIGATION or (DATA / "navigation-fixed-hooks-type2.json").is_file():
            types.add(2)
        devices = {r["device"]: r["fields"]["SMHook_Type"] for r in sources
                   if r.get("kind") == "SMHook" and r["fields"]["SMHook_Type"] in types}
        self.assertEqual(set(devices.values()), types)
        # Unplaced records have an ID and a reason, but no hook_type field.
        self.assertEqual({(r["device"], r["link_id"]) for r in entries},
                         {(device, f"SMHook|{device}|type{kind}") for device, kind in devices.items()})
        for link in survey["links"]:
            self.assertFalse(link["verified"])
            kind = devices[link["device"]]
            self.assertEqual((link["kind"], link["hook_type"], link["offset_cm"]),
                             ("SMHook", kind, 38 if kind == 3 else 0))
            self.assertEqual(link["fixed_hook_revision"], self.nav.info["fixed_hook_revision"])
            origin = (link.get("observation") or {}).get("trigger_feet_cm", link["trigger_cm"])
            prediction = self.nav.fixed_landing(link["device"], origin)
            self.assertEqual(prediction["status"], "ok")
            self.assertEqual(prediction["expected_surface"], link["to_surface"])
            self.assertEqual(prediction["landing_cm"], link["landing_cm"])
            if kind == 3:
                self.assertAlmostEqual(math.dist(link["expected_feet_cm"][:2], link["configured_target_cm"][:2]), 38)
            else:
                base = self.nav.locate(link["configured_target_cm"])
                self.assertEqual(base["status"], "ok")
                self.assertEqual(link["expected_feet_cm"], base["feet_cm"])
                self.assertEqual(link["landing_cm"], link["expected_feet_cm"])
                self.assertEqual(link["to_surface"], base["surface"])

    @unittest.skipUnless((DATA / "navigation-rapid-ascents.json").is_file(), "Build the rapid ascent survey first")
    def test_available_ascent_paths_are_distinct_from_immediate_permission(self):
        from plans.silver_city.src.services.device_navigation import first_leg
        catalog = self.nav.rapid_ascents()
        self.assertEqual(catalog["status"], "ok")
        self.assertEqual(len(catalog["links"]), self.nav.info["rapid_ascent_links"])
        self.assertEqual(len(catalog["unplaced"]), self.nav.info["unplaced_ascents"])
        self.assertEqual(self.nav.rapid_ascents(0)["status"], "invalid_request")
        self.assertEqual(self.nav.rapid_ascents(9999999)["status"], "unknown_connection")
        for link in catalog["links"]:
            self.assertFalse(link["verified"])
            self.assertGreater(link["trigger_radius_cm"], 0)
            start, end = link["trigger_cm"], link["landing_cm"]
            self.assertGreater(end[2], start[2])
            self.assertNotEqual(link["aim_xyz_cm"], start)
            plan = self.nav.plan(start, end, rapid_ascents="estimated", via_device=link["link_id"])
            self.assertTrue(plan.get("planning_only"), link["link_id"])
            _, action = first_leg(plan, self.nav)
            self.assertEqual(action["link_id"], link["link_id"])
            self.assertEqual(action["trigger_radius_cm"], link["trigger_radius_cm"])
        link = next(l for l in catalog["links"] if l["evidence"] == "estimated")
        start, goal, key = link["trigger_cm"], link["landing_cm"], link["link_id"]
        def trial(**changes):
            opts = dict(via_device=key, rapid_ascents="estimated", capabilities=["SMRapidAscent"])
            return self.nav.plan(start, goal, **{**opts, **changes})["status"]
        self.assertEqual(trial(rapid_ascents="observed"), "link_unverified")
        self.assertEqual(trial(rapid_ascents=None), "link_unverified")
        self.assertEqual(trial(rapid_ascents=True), "invalid_rapid_ascents")
        self.assertEqual(trial(capabilities=[]), "conditions_unmet")
        self.assertEqual(trial(disabled=[key]), "temporarily_blocked")
        self.assertEqual(trial(rapid_ascent_revision="old"), "rapid_ascent_revision_mismatch")
        self.assertEqual(trial(link_states={key: dict(verified=False)}), "link_unverified")
        self.assertEqual(trial(via_device="unknown"), "unknown_connection")

    @unittest.skipUnless((DATA / "navigation-rapid-descents.json").is_file(), "Build the descent survey first")
    def test_rapid_descents_are_directed_and_preview_only(self):
        from plans.silver_city.src.services.device_navigation import at_trigger, first_leg
        catalog = self.nav.rapid_descents()
        self.assertEqual(catalog["status"], "ok")
        self.assertEqual(len(catalog["links"]), self.nav.info["rapid_descent_links"])
        self.assertEqual(self.nav.rapid_descents(0)["status"], "invalid_request")
        for link in catalog["links"]:
            start, goal, key = link["trigger_cm"], link["landing_cm"], link["link_id"]
            self.assertLess(goal[2], start[2])
            trial = self.nav.plan(start, goal, rapid_descents="estimated", via_device=key)
            self.assertTrue(trial.get("planning_only"), key)
            _, action = first_leg(trial, self.nav)
            self.assertEqual(action["link_id"], key)
            self.assertTrue(at_trigger(start, action))
            self.assertFalse(at_trigger(goal, action))
            self.assertFalse(at_trigger(action["aim_xyz_cm"], action))
        link = next(l for l in catalog["links"] if l["evidence"] == "estimated")
        start, goal, key = link["trigger_cm"], link["landing_cm"], link["link_id"]
        def trial(**changes):
            opts = dict(via_device=key, rapid_descents="estimated", capabilities=["SMRapidDescent"])
            return self.nav.plan(start, goal, **{**opts, **changes})["status"]
        self.assertEqual(trial(rapid_descents="observed"), "link_unverified")
        self.assertEqual(trial(rapid_descents=None), "link_unverified")
        self.assertEqual(trial(rapid_descents=True), "invalid_rapid_descents")
        self.assertEqual(trial(capabilities=["SMRapidAscent"]), "conditions_unmet")
        self.assertEqual(trial(disabled=[key]), "temporarily_blocked")
        self.assertEqual(trial(rapid_descent_revision="old"), "rapid_descent_revision_mismatch")
        state = dict(available=True, verified=True, seconds=5, mesh_revision=self.nav.info["mesh_revision"])
        self.assertEqual(trial(link_states={key: dict(state, rapid_descent_revision="old")}), "link_unverified")
        state.update(rapid_descent_revision=self.nav.info["rapid_descent_revision"])
        self.assertEqual(trial(link_states={key: state}), "ok")

    def test_observed_mixed_route_replans_down_then_uses_measured_exit(self):
        report = json.loads((PLAN.parents[1] / "docs/research/pc-device-direct-30138.json").read_bytes())
        if (self.nav.info.get("mesh_revision") != report["mesh_revision"]
                or not all(self.nav.info.get("rapid_" + k + "_revision") for k in ("ascent", "descent"))):
            self.skipTest("Requires both local PC v7 device surveys")
        first, up, down = report["activations"]
        route = self.nav.plan(first["exit_cm"], report["last_walk"]["goal_cm"],
                              rapid_ascents="observed", rapid_descents="observed",
                              capabilities=["SMRapidAscent", "SMRapidDescent"])
        self.assertEqual([s["kind"] for s in route["segments"]],
                         ["walk", "SMRapidAscent", "walk", "SMRapidDescent", "walk"])
        self.assertEqual([s["link_id"] for s in route["segments"][1::2]], [up["link_id"], down["link_id"]])
        for i, event in enumerate((up, down)):
            rev = route["route_revision"]
            flight = self.nav.update(rev, event["entry_cm"], grounded=False)
            self.assertEqual(flight["pending_link"], event["link_id"])
            route = self.nav.update(rev, event["exit_cm"], grounded=True,
                                    disabled=[x["link_id"] for x in (up, down)[:i+1]])
            self.assertEqual(route["start"]["requested_cm"], event["exit_cm"])
        self.assertEqual([s["kind"] for s in route["segments"]], ["walk"])
        self.assertAlmostEqual(route["segments"][0]["length_cm"], report["last_walk"]["planned_cm"], delta=.1)
        trial = self.nav.plan_device(up["exit_cm"], "SMRapidDescent", setup_id=30138)
        self.assertEqual(trial["segments"][1]["link_id"], down["link_id"])
        self.assertEqual(self.nav.update(trial["route_revision"], up["exit_cm"], grounded=True,
                                         rapid_descent_revision="old")["status"], "relocalize")

    def test_ascent_selected_in_motion_can_replan_to_a_ground_tail(self):
        evidence = json.loads((PLAN.parents[1]/"docs/research/pc-interaction-ascent-30097.json").read_bytes())
        if (self.nav.info["mesh_revision"] != evidence["mesh_revision"]
                or not self.nav.info.get("rapid_ascent_revision")):
            self.skipTest("Requires the PC v7 ascent field survey")
        feet = evidence["action"]["initial_feet_cm"]
        flow = json.loads((PLAN.parents[1] / "docs/research/pc-device-continuous-handoff.json").read_bytes())
        goal = flow["transfers"][-1]["continuation"]["goal_cm"]
        route = self.nav.plan_device(feet, "SMRapidAscent", setup_id=30097, mode="observed", goal_cm=goal)
        self.assertEqual(route["status"], "ok")
        _, move, _ = route["segments"]
        self.assertEqual(move["observation"]["trigger_feet_cm"], feet)
        self.assertEqual(move["to_surface"], evidence["actual_surface"])
        self.assertEqual(move["evidence"], "pc_observed")
        self.assertTrue(move["recheck_before_use"])
        rev = route["route_revision"]
        self.assertEqual(self.nav.update(rev, feet, grounded=False)["pending_link"], move["link_id"])
        settled = evidence["action"]["settled"]["feet_cm"]
        rest = self.nav.update(rev, settled, grounded=True, via_device=None, rapid_ascents=None, capabilities=[])
        self.assertEqual([s["kind"] for s in rest["segments"]], ["walk"])
        self.assertEqual(rest["start"]["requested_cm"], settled)
        self.assertEqual(rest["target"]["requested_cm"], goal)

    def test_device_selection_uses_reachable_distance_and_stale_updates_do_not_repeat(self):
        if not self.nav.info.get("rapid_ascent_revision") or self.nav.info["map_version"] != "1.0.0.28":
            self.skipTest("Requires field ascent anchors on PC v7")
        feet = [141509.446192, 30292.306534, 32337.100095]
        goal = [135696.240234375, 20651.37481689453, 33243.82629394531]
        self.assertEqual(self.nav.plan_device(feet, "SMRapidAscent", mode="estimated",
                                             max_walk_cm=4000)["status"], "coverage_unknown")
        route = self.nav.plan_device(feet, "SMRapidAscent", mode="estimated", goal_cm=goal)
        walk, lift, tail = route["segments"]
        self.assertEqual((lift["setup_id"], lift["kind"]), (30145, "SMRapidAscent"))
        measured = self.nav.info["mesh_revision"] == FIELD_MESH
        self.assertEqual(lift["evidence"], "pc_observed" if measured else "estimated")
        self.assertTrue(lift["planning_only"] and lift["recheck_before_use"])
        self.assertEqual(walk["end"]["aim_xyz_cm"], lift["aim_xyz_cm"])
        self.assertAlmostEqual(tail["length_cm"], 450, delta=.1)
        one, = self.nav.rapid_ascents(30145)["links"]
        self.assertEqual(one["evidence"], lift["evidence"])
        self.assertEqual(one["rapid_ascent_revision"], self.nav.info["rapid_ascent_revision"])
        if measured:
            self.assertEqual(one["observation"], lift["observation"])
            landing = one["observation"]["landing_feet_cm"]
        else:
            self.assertNotIn("observation", one)
            self.assertNotIn("observation", lift)
            self.assertEqual(lift["end"]["feet_cm"], one["landing_cm"])
            landing = one["landing_cm"]
        rev = route["route_revision"]
        self.assertEqual(self.nav.update(rev, lift["aim_xyz_cm"], grounded=False)["pending_link"], one["link_id"])
        rest = self.nav.update(rev, landing, grounded=True,
                               via_device=None, rapid_ascents=None, capabilities=[])
        self.assertEqual(rest["start"]["requested_cm"], landing)
        self.assertEqual([s["kind"] for s in rest["segments"]], ["walk"])
        self.assertEqual(self.nav.update(rev, feet, grounded=True)["status"], "discard_stale")
        if not measured:
            self.assertEqual(self.nav.plan_device(one["trigger_cm"], "SMRapidAscent", setup_id=30145,
                                                  mode="observed")["status"], "coverage_unknown")
        other = self.nav.plan_device(one["trigger_cm"], "SMRapidAscent", setup_id=30145,
                                     mode="observed" if measured else "estimated")
        self.assertEqual(other["status"], "ok")
        self.assertEqual(self.nav.update(other["route_revision"], feet, grounded=True,
                                        rapid_ascent_revision="old")["status"], "relocalize")

    def test_fixed_30026_and_30071_approach_from_two_live_stances(self):
        if (self.nav.info["mesh_revision"] != FIELD_MESH
                or not self.nav.info.get("fixed_hook_revision")):
            self.skipTest("Requires type 3 hooks on the PC v7 field mesh")
        for setup in (30026, 30071):
            record = json.loads((PLAN.parents[1] / f"docs/research/pc-fixed-hook-{setup}.json").read_bytes())
            before, end = record["before"], record["settled"]["feet_cm"]
            start = before["feet_cm"]
            device = record["device"]
            entry = dict(kind="hook", points_cm=[before["aim_cm"]], fixed=dict(hook_type=3, status="projected",
                         **{k: before[k] for k in ("configured_target_cm", "expected_surface", "expected_feet_cm")}))
            scope = {k: record[k] for k in ("map_id", "map_version", "mesh_revision")}
            with tempfile.TemporaryDirectory() as root:
                path = Path(root) / "markers.json"
                path.write_text(json.dumps(dict(**scope, schema="silver_hook_map.v1", source_bundle="fixture",
                                                entries={device: entry})), encoding="utf8")
                index = HookMap(path)
            current = dict(world=dict(map_id=record["map_id"]), quality="ready", interaction=before["selected"],
                           pose=dict(feet_xyz_cm=start), sample=dict(source="live", game_time_s=1, read_ms=10))
            self.assertNotEqual(self.nav.plan(start, end)["status"], "ok")
            route = self.nav.plan(start, end, fixed_hooks="observed", spline_hooks="observed", grounded=True)
            first, action, last = route["segments"]
            self.assertEqual([s["kind"] for s in route["segments"]], ["walk", "SMHook", "walk"])
            self.assertTrue(route["planning_only"])
            self.assertEqual(action["device"], device)
            self.assertEqual(action["evidence"], "pc_observed")
            self.assertEqual(first["end"]["aim_xyz_cm"], before["aim_cm"])
            self.assertEqual(action["end"]["feet_cm"], last["corners_cm"][0])
            self.assertAlmostEqual(action["estimated_seconds"], record["settled"]["elapsed_ms"] / 1000)
            link, = self.nav.fixed_hooks(setup)["links"]
            self.assertIn(link["link_id"], {e["link_id"] for e in self.nav.connections(link["from_surface"])["links"]})
            predicted = predict_fixed_landing(current, index, planner=self.nav)
            self.assertEqual(predicted["link_id"], action["link_id"])
            self.assertLess(math.dist(predicted["expected_feet_cm"], action["expected_feet_cm"]), .001)
            self.assertEqual(predicted["expected_surface"], record["actual_stop_surface"])
            self.assertEqual(predicted["landing_cm"], action["end"]["feet_cm"])
            self.assertEqual(self.nav.fixed_landing(device, start, mesh_revision="old")["status"], "mesh_revision_mismatch")
            actual = dict(current, pose=dict(feet_xyz_cm=end), stationary=True, support=dict(grounded=True),
                          control=dict(can_move=True), interaction=dict(evidence=dict(busy=False)))
            checked = check_landing(predicted, actual, self.nav.locate(end))
            self.assertTrue(checked["position_ok"])
            self.assertLess(checked["error_xy_cm"], .01)
            rev = route["route_revision"]
            self.assertEqual(self.nav.update(rev, before["aim_cm"], grounded=False)["pending_link"], link["link_id"])
            tail = self.nav.update(rev, end, grounded=True)
            self.assertEqual([s["kind"] for s in tail["segments"]], ["walk"])
            self.assertEqual(tail["start"]["surface"], record["actual_stop_surface"])

    def test_hook_route_observations_replan_from_actual_feet_after_each_crossing(self):
        from plans.silver_city.src.services.device_navigation import first_leg
        docs = PLAN.parents[1] / "docs/research"
        fixed = json.loads((docs / "pc-fixed-hook-30059.json").read_bytes())
        runs = json.loads((docs / "pc-linear-hook-30073.json").read_bytes())["runs"]
        if (self.nav.info["mesh_revision"] != fixed["mesh_revision"] or
                not all(self.nav.info.get(k + "_hook_revision") for k in ("fixed", "spline"))):
            self.skipTest("Requires PC v7 with both hook surveys")
        self.assertEqual({r["direction"] for r in runs}, {"A_to_B", "B_to_A"})
        for record in [fixed, *runs]:
            with self.subTest(link=record["link_id"]):
                kind = "SMHook" if "hook_type" in record else "SMFP"
                tail = record["continuation"]
                goal = tail.get("goal_cm", tail.get("end_cm"))
                plan = self.nav.plan_device(record["walk_before"]["start_cm"], kind, mode="observed",
                                            setup_id=record["setup_id"], direction=record.get("direction"),
                                            goal_cm=goal)
                self.assertEqual(plan["status"], "ok")
                _, action = first_leg(plan, self.nav)
                self.assertEqual(action["link_id"], record["link_id"])
                self.assertEqual(action["evidence"], "pc_observed")
                self.assertTrue(action["planning_only"] and action["recheck_before_use"])
                source = action["observation"]
                self.assertEqual(source["sha256"], record["sha256"]["after.jsonl"])
                self.assertEqual(source["trigger_feet_cm"], record["before"]["feet_cm"])
                self.assertEqual(source["landing_feet_cm"], record["settled"]["feet_cm"])
                rev = plan["route_revision"]
                suspended = self.nav.update(rev, action["aim_xyz_cm"], grounded=False)
                self.assertEqual(suspended["pending_link"], action["link_id"])
                feet = record["settled"]["feet_cm"]
                rest = self.nav.update(rev, feet, grounded=True, via_device=None, capabilities=[],
                                       fixed_hooks=None, spline_hooks=None, disabled=[action["link_id"]])
                self.assertEqual(rest["start"]["requested_cm"], feet)
                self.assertEqual(rest["start"]["surface"], record["actual_stop_surface"])
                self.assertEqual([s["kind"] for s in rest["segments"]], ["walk"])
                self.assertGreater(rest["segments"][0]["length_cm"], 250)
                self.assertIsNone(first_leg(rest, self.nav)[1])

    def test_ordered_four_device_types_keep_only_the_unfinished_directions(self):
        from plans.silver_city.src.services.device_navigation import first_leg
        if (self.nav.info["map_version"] != "1.0.0.28" or not all(self.nav.info.get(k + "_revision")
                for k in ("fixed_hook", "spline_hook", "rapid_ascent", "rapid_descent"))):
            self.skipTest("Requires all four PC v7 device surveys")
        options = dict(route_style="stable", fixed_hooks="observed", spline_hooks="observed",
                       rapid_ascents="observed", rapid_descents="observed")
        ids = ["SMHook|special:100001001001:30059|type3", "SMFP|special:100001001001:30073|B_to_A"]
        for kind, num in (("SMRapidAscent", 30145), ("SMRapidAscent", 30142), ("SMRapidDescent", 30138)):
            ids.append(f"{kind}|special:100001001001:{num}:trigger|special:100001001001:{num}:target")
        start = [142951.177497, 34710.247134, 32126.194961]
        goal = [142625., 18755.000305, 31870.007324]
        route = self.nav.plan(start, goal, grounded=True, via_devices=ids, **options)
        measured = self.nav.info["mesh_revision"] == FIELD_MESH
        if not measured:
            self.assertEqual(route["status"], "link_unverified")
            options.update(fixed_hooks="estimated", spline_hooks="estimated",
                           rapid_ascents="estimated", rapid_descents="estimated")
            route = self.nav.plan(start, goal, grounded=True, via_devices=ids, **options)
        for i, key in enumerate(ids):
            self.assertEqual(route["status"], "ok")
            self.assertEqual([s["link_id"] for s in route["segments"][1::2]], ids[i:])
            _, action = first_leg(route, self.nav)
            self.assertTrue(action["planning_only"] and action["recheck_before_use"])
            self.assertEqual(action["evidence"], "pc_observed" if measured else "estimated")
            rev = route["route_revision"]
            self.assertEqual(self.nav.update(rev, action["aim_xyz_cm"], grounded=False)["pending_link"], key)
            if measured:
                feet = action["observation"]["landing_feet_cm"]
            else:
                self.assertNotIn("observation", action)
                feet = action["end"]["feet_cm"]
                self.assertEqual(self.nav.locate(feet, surface=action["to_surface"])["status"], "ok")
            tail = ids[i+1:]
            changes = {} if tail else dict(capabilities=[])
            route = self.nav.update(rev, feet, grounded=True, via_devices=tail or None,
                                    disabled=ids[:i+1], **changes)
            self.assertEqual(route["start"]["requested_cm"], feet)
            self.assertEqual(route["target"]["requested_cm"], goal)
            self.assertEqual(self.nav.update(rev, feet, grounded=True)["status"], "discard_stale")
        self.assertEqual([s["kind"] for s in route["segments"]], ["walk"])
        self.assertIsNone(first_leg(route, self.nav)[1])

    def test_prepared_heights_match_full_sampling_at_real_landing(self):
        from plans.silver_city.src.services.device_navigation import first_leg
        from plans.silver_city.src.services.device_travel import prepare_exit
        report = json.loads((PLAN.parents[1] / "docs/research/pc-five-device-route.json").read_bytes())
        if (self.nav.info["mesh_revision"] != report["map"]["mesh_revision"] or
                not all(self.nav.info.get(k + "_revision") for k in
                        ("fixed_hook", "spline_hook", "rapid_ascent", "rapid_descent"))):
            self.skipTest("Requires all four PC v7 device surveys")
        opts = dict(route_style="stable", fixed_hooks="observed", spline_hooks="observed",
                    rapid_ascents="observed", rapid_descents="observed")
        ids = [s["link_id"] for s in report["stages"]]
        route = self.nav.plan(report["start_cm"], report["goal_cm"], grounded=True, via_devices=ids, **opts)
        for i, field in enumerate(report["stages"]):
            rev = route["route_revision"]
            key = ids[i]
            self.assertEqual(self.nav.update(rev, field["origin_cm"], grounded=False)["pending_link"], key)
            opts = dict(disabled=ids[:i+1], via_devices=ids[i+1:] or None, via_device=None)
            if i == len(ids)-1:
                opts.update(capabilities=[])
            token, profiles, status, *_ = prepare_exit(self.nav, rev, {
                "link_id": key, "expected_feet_cm": field["expected_cm"]}, opts)
            self.assertEqual(status, "ok")
            self.assertIsNotNone(token)
            self.assertTrue(profiles)
            self.assertEqual(self.nav.probe(rev, field["landing_cm"])["status"], "airborne")
            route = self.nav.update(rev, field["landing_cm"], grounded=True, landing_token=token, **opts)
            self.assertEqual(route.get("landing_token"), token)
            self.assertEqual(route["start"]["requested_cm"], field["landing_cm"])
            self.assertEqual(first_leg(route, self.nav, profiles=profiles), first_leg(route, self.nav))

    @unittest.skipUnless((DATA / "navigation-spline-hooks.json").is_file(), "Build the PC hook survey first")
    def test_spline_hook_ground_endpoints_and_unknown_device(self):
        catalog = self.nav.spline_hooks()
        self.assertEqual(catalog["status"], "ok")
        self.assertEqual(len(catalog["links"]), self.nav.info["spline_hook_directions"])
        self.assertEqual(len(catalog["unplaced"]), self.nav.info["unplaced_spline_directions"])
        ids = {r["link_id"] for r in catalog["links"] + catalog["unplaced"]}
        self.assertEqual(len(ids), len(catalog["links"]) + len(catalog["unplaced"]))
        self.assertEqual(self.nav.spline_hooks(-1)["status"], "invalid_request")
        self.assertEqual(self.nav.spline_hooks(999999999)["status"], "unknown_connection")
        for link in catalog["links"]:
            self.assertFalse(link["verified"])
            self.assertEqual(link["kind"], "SMFP")
            self.assertEqual(link["spline_hook_revision"], self.nav.info["spline_hook_revision"])
            self.assertIn(link["direction"], ("A_to_B", "B_to_A"))
            for key, point in (("from_surface", "trigger_cm"), ("to_surface", "landing_cm")):
                self.assertEqual(self.nav.locate(link[point], surface=link[key])["status"], "ok")
            self.assertNotEqual(link["trigger_cm"], link["aim_xyz_cm"])

    def test_pc_10179_link_between_two_real_walks_in_both_directions(self):
        if (self.nav.info["mesh_revision"] != FIELD_MESH
                or not self.nav.info.get("spline_hook_revision")):
            self.skipTest("Requires the v7 hook survey calibrated with PC 1.0.0.33")
        a = [77159.177653, 79819.698079, 36250.493368]
        b = [81283.452148, 79970.430908, 35505.827026]
        seen = self.nav.spline_hooks(10179)["links"]
        self.assertEqual({r["direction"] for r in seen}, {"A_to_B", "B_to_A"})
        for start, end, direction in [(a, b, "A_to_B"), (b, a, "B_to_A")]:
            self.assertNotEqual(self.nav.plan(start, end)["status"], "ok")
            answer = self.nav.plan(start, end, spline_hooks="observed", grounded=True)
            self.assertTrue(answer["planning_only"])
            first, hook, last = answer["segments"]
            self.assertEqual((first["kind"], hook["kind"], last["kind"]), ("walk", "SMFP", "walk"))
            self.assertEqual(hook["direction"], direction)
            self.assertEqual(hook["setup_id"], 10179)
            self.assertEqual(hook["evidence"], "pc_observed")
            self.assertEqual(hook["observation"]["client"], "1.0.0.33")
            self.assertEqual(first["end"]["aim_xyz_cm"], hook["geometry"]["rail_cm"][0])
            self.assertLess(hook["geometry"]["aim_distance_cm"], 200)
            self.assertEqual(first["corners_cm"][-1], hook["trigger"]["feet_cm"])
            self.assertEqual(last["corners_cm"][0], hook["end"]["feet_cm"])
            self.assertGreater(min(first["length_cm"], last["length_cm"]), 700)
            local = self.nav.connections(hook["from_surface"])
            self.assertIn(hook["link_id"], {e["link_id"] for e in local["links"]})
            revision = answer["route_revision"]
            inside = self.nav.update(revision, hook["trigger"]["feet_cm"], grounded=True, compact=True)
            self.assertEqual(inside["segments"][1]["link_id"], hook["link_id"])
            air = self.nav.update(inside["route_revision"], hook["aim_xyz_cm"], grounded=False)
            self.assertEqual(air["pending_link"], hook["link_id"])
            # A measured landing is slightly off the map in Z. Reacquire the floor from real feet.
            record = "pc-linear-hook.json" if direction == "A_to_B" else "pc-linear-hook-return.json"
            field = json.loads((PLAN.parents[1] / "docs/research" / record).read_bytes())
            feet = (field.get("timeline") or field["trajectory"])["settled"]["feet_cm"]
            self.assertEqual(hook["observation"]["landing_feet_cm"], feet)
            rest = self.nav.update(air["route_revision"], feet, grounded=True)
            self.assertEqual(rest["start"]["surface"], hook["to_surface"])
            self.assertEqual([s["kind"] for s in rest["segments"]], ["walk"])
            self.assertNotIn("planning_only", rest)
            self.assertEqual(self.nav.plan(start, end, spline_hooks="observed",
                                          disabled=[hook["link_id"]])["status"], "temporarily_blocked")

    @unittest.skipUnless((DATA / "navigation-spline-hooks.json").is_file(), "Build the PC hook survey first")
    def test_endpoint_aims_match_integer_prompts_on_their_own_end(self):
        """The display chord for the reverse of 50122 used to miss the 2 cm marker threshold."""
        source = PLAN / "data/extracted/pc-1.0.0.25/navigation"
        if not (source / ".work/logic").is_dir():
            self.skipTest("Local hook configuration tables required")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "hook-index.json"
            subprocess.run([sys.executable, "-B", str(PLAN / "reproduction/python/export_hook_index.py"),
                            str(DATA), str(source), str(target)], check=True, timeout=60)
            index = HookMap(target)
        for link in self.nav.spline_hooks()["links"]:
            evidence = dict(zip("xyz", map(round, link["aim_xyz_cm"])))
            item = dict(kind="spline_hook", selection="selected", id_type="move_point",
                        selected_id=1, point_id=1, evidence=evidence)
            hit = index.match(dict(world=dict(map_id="SP_OW_Main"), interaction=item))
            self.assertIsNotNone(hit, link["link_id"])
            self.assertEqual(hit["device"], link["device"])
            track = hit["track"]
            along = track["from_a_cm" if link["direction"] == "A_to_B" else "from_b_cm"]
            self.assertIsNotNone(along, link["link_id"])
            self.assertLess(along, min(250, track["length_cm"] * .2))

    def test_gap_lookup_and_reconstructed_ascent_with_simulated_permission(self):
        gaps = json.loads((DATA / "navigation-gaps.json").read_text(encoding="utf-8"))
        name, _, _, x0, x1, y0, y1, z0, z1 = gaps["unplaced_cells"][0]
        diag = self.nav.coverage([(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2])
        self.assertIn(name, [cell["asset"] for cell in diag["unplaced_cells"]])

        anchors = json.loads((DATA / "navigation-anchors.json").read_text(encoding="utf-8"))
        nodes = {n["id"]: n for n in anchors["nodes"]}
        for link in anchors["links"]:
            if link["kind"] != "SMRapidAscent":
                continue
            a, b = nodes[link["from"]], nodes[link["to"]]
            request = dict(feet_cm=a["xyz_cm"], goal_cm=b["xyz_cm"], surface=a["polygon_ref"],
                           goal_surface=b["polygon_ref"], capabilities=[link["kind"]])
            if self.nav.plan(**request)["status"] == "link_unverified":
                break
        else:
            self.fail("Expected a separated pair with an unverified ascent")
        key = "|".join([link["kind"], link["from"], link["to"]])
        simulated = dict(mesh_revision=self.nav.info["mesh_revision"], verified=True, available=True, seconds=3)
        request["link_states"] = {key: simulated}
        route = self.nav.plan(**request)
        self.assertEqual(route["status"], "ok")
        self.assertEqual(route["segments"][1]["link_id"], key)
        self.assertEqual(self.nav.plan(**request, disabled=[key])["status"], "temporarily_blocked")

    def test_step_through_walk_corridor(self):
        route = self.nav.plan(**self.examples["long"]["request"])
        walk, = route["segments"]
        for i, face in enumerate(walk["polygons"]):
            points = face["vertices_cm"]
            center = [sum(axis) / len(points) for axis in zip(*points)]
            hit = self.nav.surfaces(center, surface=face["surface"])
            self.assertEqual(hit["status"], "ok")
            result = self.nav.update(route["route_revision"], hit["candidates"][0]["feet_cm"],
                                     surface=face["surface"], grounded=True, compact=True)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["route_revision"], route["route_revision"])
            self.assertEqual(result["segments"][0]["corridor"], walk["corridor"][i:])

    @unittest.skipUnless((DATA / "vault-check.json").is_file(), "Build the optional crossing survey first")
    def test_vault_directions_are_separate_and_not_enabled_by_geometry(self):
        report = json.loads((DATA / "vault-check.json").read_text(encoding="utf-8"))
        self.assertEqual(report["vault_revision"], self.nav.info["vault_revision"])
        self.assertEqual(report["directions"], self.nav.info["directed_vault_candidates"])
        row = report["sample"]
        ab = self.nav.vault(row["ab"])
        ba = self.nav.vault(row["ba"])
        self.assertEqual(ab["from_surface"], ba["to_surface"])
        self.assertEqual(ab["trigger_cm"], ba["landing_cm"])
        self.assertFalse(ab["verified"] or ba["verified"])
        self.assertIn(row["ab"], self.nav.connections(ab["from_surface"])["vault_ids"])
        self.assertEqual(self.nav.vault("missing")["status"], "unknown_connection")
        result = self.nav.plan(ab["trigger_cm"], ab["landing_cm"], capabilities=["vault"])
        self.assertFalse(any(s["kind"] == "vault" for s in result.get("segments", [])))
