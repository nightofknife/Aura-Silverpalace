"""Independent navigation tests. No client, bridge or input controller is required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from plans.silver_city.src.services.interaction_map import HookMap
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

PLAN = Path(__file__).resolve().parents[1] / "plans/silver_city"
VIEWER = PLAN / "map-viewer"
DATA = Path(os.environ.get("GRAYBOX_NAV_SOURCE", PLAN / "data/extracted/pc-1.0.0.25/navigation"))
HAS_NODE = bool(shutil.which("node") and (VIEWER / "node_modules/recast-navigation").is_dir())


@unittest.skipUnless(HAS_NODE, "Install map-viewer dependencies for Recast tests")
class TestSyntheticNavigation(unittest.TestCase):
    def test_synthetic_mesh(self):
        subprocess.run(
            ["node", "--test", *(str(VIEWER / "test" / name) for name in (
                "silver_navigation.test.mjs", "recast_tiles.test.mjs", "stable_navigation.test.mjs",
                "pc_obstacle_contacts.test.mjs", "spline_hooks.test.mjs",
            ))],
            check=True, timeout=60,
        )


@unittest.skipUnless(HAS_NODE and (DATA / "navigation-examples.json").is_file(), "Build local PC navigation first")
class TestPCNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples = json.loads((DATA / "navigation-examples.json").read_text(encoding="utf-8"))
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
        if (self.nav.info["mesh_revision"] != "050cf0d463106a76454c5a264c6062d62edad436c4b11eecd0a1c3960e4fe8a7"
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
