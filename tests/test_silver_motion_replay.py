"""Contract checks against a translated live trace and synthetic interruptions."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

import fastjsonschema

from tools.silver_motion_replay import replay


DOCS = Path(__file__).resolve().parents[1] / "docs"
VALIDATE = fastjsonschema.compile(json.loads((DOCS/"pre-design/movement-state.schema.json").read_text("utf8")))
SPRINT = json.loads((DOCS/"research/movement-sprint-jump.json").read_text("utf8"))


class ReplayTests(unittest.TestCase):
    def test_real_sprint_jump_does_not_invent_ground_or_stamina(self):
        states = list(replay(SPRINT))
        self.assertEqual(len(states), 43)
        for state in states:
            VALIDATE(state)
            self.assertEqual(state["quality"], "partial")
            for field in ("support", "control", "stamina", "world", "progress"):
                self.assertIsNone(state[field])
        self.assertIsNone(states[0]["velocity"])
        self.assertIsNone(states[0]["stationary"])
        self.assertTrue(any(s["vertical_trend"] == "rising" for s in states))
        self.assertTrue(any(s["vertical_trend"] == "falling" and not s["command"]["direction_active"]
                            and s["velocity"]["xy_cm_s"] > 600 and s["stationary"] is False for s in states))
        self.assertTrue(states[-1]["stationary"])
        self.assertEqual(states[-1]["velocity"]["xyz_cm_s"], [0, 0, 0])

    def test_replay_is_causal_and_supports_nested_cli_receipts(self):
        shortened = {**SPRINT, "trace": SPRINT["trace"][:16]}
        cli = {"run": {"detail": {"final_result": {"user_data": {"movement": shortened}}}}}
        self.assertEqual(list(replay(cli)), list(replay(SPRINT))[:16])
        with self.assertRaises(ValueError):
            list(replay({"trace": []}))

    def test_no_speed_or_stationarity_across_invalid_samples(self):
        for reason, override in [
                ("clock_reset", {"ms": 0.}), ("sample_gap", {"ms": 2100.}),
                ("slow_read", {"read_ms": 400.}), ("position_jump", {"feet_xyz_cm": [90000., 0., 0.]}),
                ("missing_pose", {"feet_xyz_cm": None}), ("missing_pose", {"yaw": float("nan")})]:
            data = deepcopy(SPRINT)
            data["trace"][9].update(override)
            state = list(replay(data))[9]
            with self.subTest(reason=reason):
                VALIDATE(state)
                self.assertEqual(state["sample"]["epoch"], 1)
                self.assertEqual(state["sample"]["reset"], reason)
                self.assertIsNone(state["stationary"])
                self.assertIsNone(state["velocity"])
                self.assertEqual(state["vertical_trend"], "unknown")
                if reason in ("slow_read", "missing_pose"):
                    self.assertIsNone(state["pose"])
                    self.assertEqual(state["quality"], "invalid")

    def test_angle_wrap_uses_actual_time(self):
        data = deepcopy(SPRINT)
        data["trace"] = data["trace"][:2]
        data["trace"][0].update(ms=0., yaw=179., character_yaw=-179.)
        data["trace"][1].update(ms=100., yaw=-179., character_yaw=179., feet_xyz_cm=[-42., 0., 0.])
        result = list(replay(data))[-1]
        VALIDATE(result)
        self.assertEqual(result["velocity"]["camera_yaw_deg_s"], 20.)
        self.assertEqual(result["velocity"]["character_yaw_deg_s"], -20.)
        self.assertGreater(result["velocity"]["forward_cm_s"], 419.)

    def test_arrival_contract_requires_live_same_surface_stopped_and_grounded(self):
        state = list(replay(SPRINT))[-1]
        state["sample"].update(source="live", coordinate_frame="world")
        state.update(quality="ready", control=dict(source="game", age_ms=30, context="world",
                     can_move=True, can_jump=None, can_sprint=None, can_look=True),
                     support=dict(source="game", age_ms=10, grounded=True, mode="walking",
                                  sprinting=False, base_id=None),
                     world=dict(source="combined", age_ms=40, map_id="a", instance_id="b",
                                floor_id="ground", surface_id="polygon-1"),
                     progress=dict(segment_id="walk-1", age_ms=30, along_cm=131, lateral_cm=0,
                                   remaining_cm=0, height_ok=True, surface_matches=True, within_xy=True,
                                   blocked=False, arrived=True))
        VALIDATE(state)
        for section, key, value in (
                ("sample", "source", "replay"), ("support", "grounded", None), ("control", "context", "menu"),
                ("world", "surface_id", None), ("progress", "height_ok", False), ("progress", "surface_matches", False),
                ("progress", "within_xy", False), ("progress", "age_ms", 500), ("progress", "blocked", True)):
            bad = deepcopy(state)
            bad[section][key] = value
            with self.subTest(field=key), self.assertRaises(fastjsonschema.JsonSchemaException):
                VALIDATE(bad)
