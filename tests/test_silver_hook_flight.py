"""PC sliding hooks. All fixtures are either synthetic or saved, with no game connection."""
import json
import math
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

from plans.silver_city.src.services.hook_flight import (
    exit_ray, predict_touchdown, project_feet, travel_direction,
)
from plans.silver_city.src.services.interaction_landing import check_landing


FIELD = json.loads((Path(__file__).resolve().parents[1] / "docs/research/pc-linear-hook.json").read_bytes())
WORLD = FIELD["before"]["map_match"]["map_id"]
REV = FIELD["before"]["map_match"]["mesh_revision"]


def frame(ms, p, v=None):
    return dict(quality="ready", sample=dict(ms=ms, source="live", epoch=0, generation=1),
                pose=dict(feet_xyz_cm=p), velocity=dict(source="game", xyz_cm_s=v or [0, 0, 0]),
                interaction=dict(evidence=dict(busy=v is None)), control=dict(paused=False, can_move=True),
                support=dict(grounded=False, falling=v is not None), world=dict(map_id=WORLD))


def falling():
    return [frame(i*50, [200*t, 0, 200-100*t-500*t*t], [200, 0, -100-1000*t])
            for i in range(4) for t in (i*.05,)]


def column(*layers):
    return dict(status="ok", mesh_revision=REV, map_id=WORLD,
                candidates=[dict(surface=s, feet_cm=p) for s, p in layers])


class Direction(TestCase):
    def test_projection_uses_xy_but_measures_3d_arc(self):
        p = project_feet([[0, 0, 0], [60, 0, 80], [60, 100, 80]], [60, 55, -134])
        self.assertAlmostEqual(p["error_xy_cm"], 0)
        self.assertEqual((p["station_cm"], p["length_cm"], p["below_line_cm"]), (155, 200, 214))
        self.assertIsNone(project_feet([[0, 0, 0], [0, 0, 5]], [0, 0, -10]))
        cross = [[-60, -60, 0], [60, 60, 0], [-60, 60, 30], [60, -60, 30]]
        self.assertIsNone(project_feet(cross, [0, 0, -200]))

    def test_direction_needs_actual_slide_past_marker_even_with_zero_velocity(self):
        line = [[0, 0, 214], [500, 0, 214]]
        for xs, direction in [([210, 240, 270], "A_to_B"), ([170, 140, 110], "B_to_A"),
                              ([120, 140, 150], None), ([180, 230, 225], None)]:
            frames = [frame(33*i, [x, 0, 0]) for i, x in enumerate(xs)]
            self.assertEqual(travel_direction(line, 200, frames), direction)
            self.assertIsNone(travel_direction(line, None, frames))
            self.assertIsNone(travel_direction(line, 200, frames[:2]))
            frames[1]["interaction"]["evidence"]["busy"] = None
            self.assertIsNone(travel_direction(line, 200, frames))

    def test_exit_tangent_is_directed_and_range_is_unspecified(self):
        line = [[0, 0, 0], [50, 0, 0], [50, 30, -15]]
        self.assertEqual(exit_ray(line, "B_to_A"), dict(endpoint_cm=line[0], unit_xy=[-1, 0]))
        self.assertEqual(exit_ray(line, "A_to_B"), dict(endpoint_cm=line[-1], unit_xy=[0, 1]))
        self.assertIsNone(exit_ray(line, None))
        self.assertIsNone(exit_ray([[0, 0, 10], [0, 0, 0]], "A_to_B"))


class Touchdown(TestCase):
    def test_pc_10179_pre_press_return_forecast_uses_only_the_outbound_flight(self):
        saved = json.loads((Path(__file__).resolve().parents[1] /
                            "docs/research/pc-linear-hook-return.json").read_bytes())
        plan = saved["forecast"]
        self.assertEqual(plan["sha256"], "5408239c9bf024ae054db94217cf665f6636bbb3c39e97844c16fb4fe08fc1e8")
        self.assertLess(plan["created_utc"], saved["input"]["submitted_utc"])
        self.assertEqual(plan["mesh_revision"], REV)
        self.assertEqual(plan["device"], FIELD["before"]["map_match"]["device"])
        # Remap the outgoing flight at B to the authored endpoint and tangent at A.
        a, b = plan["exit_cm"], FIELD["before"]["map_match"]["track"]["b_cm"]
        ux, uy = plan["exit_xy"]
        states = []
        for old in FIELD["replay"]["states"]:
            p, v = old["feet_cm"], old["v_cm_s"]
            along, speed = math.dist(p[:2], b[:2]), math.hypot(*v[:2])
            states.append(frame(old["t_ms"], [a[0]+ux*along, a[1]+uy*along, a[2]+p[2]-b[2]],
                                [ux*speed, uy*speed, v[2]]))

        def surfaces(p):
            x, y, z = min(plan["surface_queries_xyz_cm"], key=lambda q: math.dist(p[:2], q[:2]))
            self.assertLess(math.dist(p[:2], (x, y)), .01)
            return column((plan["original_surface"], [x, y, z-plan["surface_bias_cm"]]))

        nav = Mock()
        nav.surfaces.side_effect = surfaces
        touchdown = predict_touchdown(states, nav, mesh_revision=REV)
        first = touchdown["expected_feet_cm"]
        self.assertLess(math.dist(first, plan["first_contact_cm"]), .01)
        drift = FIELD["exit"]["post_ground_drift_xy_cm"]
        stop = [first[0]+ux*drift, first[1]+uy*drift, first[2]]
        stop[2] = surfaces(stop)["candidates"][0]["feet_cm"][2]
        self.assertLess(math.dist(stop, plan["expected_feet_cm"]), .01)

        actual = saved["trajectory"]
        self.assertEqual(actual["direction"], "B_to_A")
        self.assertEqual(touchdown["expected_surface"], saved["measured"]["first_surface"])
        self.assertEqual(touchdown["expected_surface"], saved["measured"]["stop_surface"])
        self.assertAlmostEqual(math.dist(first[:2], actual["contact"]["feet_cm"][:2]), 3.871, delta=.01)
        self.assertAlmostEqual(math.dist(stop[:2], actual["settled"]["feet_cm"][:2]), 4.274, delta=.01)
        self.assertAlmostEqual(math.dist(stop, actual["settled"]["feet_cm"]), 8.841, delta=.01)

    def test_first_intersection_in_multilevel_column(self):
        nav = Mock()
        nav.surfaces.side_effect = lambda p: column((1, [*p[:2], -90]), (2, [*p[:2], 400]), (3, [*p[:2], 0]))
        result = predict_touchdown(falling(), nav, mesh_revision=REV)
        self.assertEqual(result["expected_surface"], 3)
        self.assertAlmostEqual(result["gravity_cm_s2"], 1000)
        self.assertAlmostEqual(result["expected_feet_cm"][0], 200*(math.sqrt(.41)-.1))
        self.assertAlmostEqual(result["expected_feet_cm"][2], 0)
        self.assertTrue(result["prediction_only"])

    def test_no_estimate_when_busy_grounded_or_discontinuous(self):
        nav = Mock()
        self.assertIsNone(predict_touchdown(falling()[:3], nav, mesh_revision=REV))
        for field, values in [
            ("interaction", dict(evidence=dict(busy=True))), ("interaction", dict(evidence={})),
            ("support", dict(grounded=True)), ("support", dict(falling=False)),
            ("sample", dict(duplicate=True)), ("sample", dict(generation=2)),
            ("sample", dict(ms=None)), ("sample", dict(ms=550)), ("sample", dict(reset="teleport")),
            ("world", dict(map_id="other")), ("control", dict(paused=True)),
            ("velocity", dict(source="derived")), ("velocity", dict(xyz_cm_s=[0, 0, -150])),
            ("velocity", dict(xyz_cm_s=[200, 0, -140])), ("velocity", dict(xyz_cm_s=[0, 200, -150])),
            ("pose", dict(feet_xyz_cm=[10, 15, 193.75])),
        ]:
            with self.subTest(field=field, values=values):
                frames = falling()
                frames[1][field].update(values)
                self.assertIsNone(predict_touchdown(frames, nav, mesh_revision=REV))
        nav.surfaces.assert_not_called()

    def test_incomplete_or_incompatible_floor(self):
        for info in [None, column(), dict(column(), status="missing"),
                     dict(column((7, [0, 0, 0])), map_id="other"),
                     dict(column((7, [0, 0, 0])), mesh_revision="other")]:
            nav = Mock()
            nav.surfaces.return_value = info
            self.assertIsNone(predict_touchdown(falling(), nav, mesh_revision=REV))
        nav.surfaces.side_effect = lambda p: column((1, [*p[:2], 172 if p[0] >= 43 else 0]))
        self.assertIsNone(predict_touchdown(falling(), nav, mesh_revision=REV))

    def test_pc_10179_prefix_without_ground_or_stop_in_predictor(self):
        saved = FIELD["replay"]
        frames = [frame(p["t_ms"], p["feet_cm"], p["v_cm_s"]) for p in saved["states"]]
        queries = saved["surface_queries"]

        def surfaces(p):
            x, y, z = min(queries, key=lambda q: math.dist(p[:2], q[:2]))
            self.assertLess(math.dist(p[:2], (x, y)), .01)
            return column((5526648, [x, y, 34843.8263]), (5526689, [x, y, z]))

        nav = Mock()
        nav.surfaces.side_effect = surfaces
        prediction = predict_touchdown(frames, nav, mesh_revision=REV)
        self.assertAlmostEqual(prediction["gravity_cm_s2"], 1715.008, delta=.01)
        self.assertAlmostEqual(prediction["time_to_contact_s"], .3108, delta=.0001)
        self.assertEqual(prediction["expected_surface"], 5526689)
        self.assertNotEqual(FIELD["before"]["ground_under_b"]["surface"], prediction["expected_surface"])
        ground = FIELD["timeline"]["first_ground"]["feet_cm"]
        self.assertAlmostEqual(math.dist(prediction["expected_feet_cm"][:2], ground[:2]), 3.151, delta=.01)
        stop = FIELD["timeline"]["settled"]
        state = frame(stop["t_ms"], stop["feet_cm"], [0, 0, 0])
        loc = dict(status="ok", map_id=WORLD, mesh_revision=REV, requested_cm=stop["feet_cm"],
                   surface=FIELD["exit"]["stop_floor"])
        self.assertIsNone(check_landing(prediction, state, loc))
        state.update(stationary=True, support=dict(grounded=True, falling=False))
        check = check_landing(prediction, state, loc)
        self.assertTrue(check["position_ok"])
        self.assertAlmostEqual(check["error_xy_cm"], 12.4745, delta=.01)
        ray = exit_ray(FIELD["exit"]["terminal_segment_cm"], FIELD["slide"]["direction"])
        dx, dy = [p-b for p, b in zip(stop["feet_cm"][:2], ray["endpoint_cm"][:2])]
        ux, uy = ray["unit_xy"]
        self.assertLess(abs(dx*uy-dy*ux), .01)
        self.assertGreater(dx*ux+dy*uy, 475)
