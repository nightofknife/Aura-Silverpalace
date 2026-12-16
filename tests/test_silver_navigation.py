"""Independent navigation tests. No client, bridge or input controller is required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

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
                "pc_obstacle_contacts.test.mjs",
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
