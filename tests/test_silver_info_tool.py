"""Offline tests for the unified Silver Palace player/camera info interface."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from plans.silver_city.src.services.info_controller import (
    FIELD_ORDER,
    MockInfoController,
    SilverInfoService,
    parse_json_request,
)

ROOT = Path(__file__).resolve().parents[1]


class InfoStatusTests(unittest.TestCase):
    def test_missing_denied_busy_and_transport_errors_are_distinct(self):
        from plans.silver_city.src.services import tab_hook_backend as transport
        from plans.silver_city.src.services.info_hook_backend import HookInfoController

        busy = OSError("busy")
        busy.winerror = 231
        for exc, reason in [(FileNotFoundError("missing"), "bridge_not_loaded"),
                            (PermissionError("denied"), "bridge_access_denied"),
                            (busy, "bridge_busy"), (OSError("io"), "bridge_io_error")]:
            backend = HookInfoController(pid=42)
            with self.subTest(reason=reason), patch.object(backend, "_resolve_target", return_value=(42, None, None)), \
                    patch.object(transport, "open", side_effect=exc, create=True), \
                    patch.object(transport.time, "monotonic", side_effect=[0, 2]):
                self.assertEqual(backend.probe()["reason"], reason)

    def test_no_retry_after_status_query_was_written(self):
        from plans.silver_city.src.services import tab_hook_backend as transport
        from plans.silver_city.src.services.info_hook_backend import HookInfoController

        backend = HookInfoController(pid=42)
        pipe = MagicMock()
        pipe.read.side_effect = BrokenPipeError("disconnected")
        with patch.object(backend, "_resolve_target", return_value=(42, None, None)), \
                patch.object(transport, "open", return_value=pipe, create=True) as opened:
            self.assertEqual(backend.probe()["reason"], "bridge_io_error")
        opened.assert_called_once()
        pipe.write.assert_called_once_with(b"PING 500\n")

    def test_status_exposes_fields_and_metadata(self):
        result = SilverInfoService(MockInfoController()).status()
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual(result["schema"], "silver_pose.v1")
        self.assertEqual(result["version"], "1.0.0.26")
        self.assertEqual(result["backend"], "mock")
        self.assertEqual(result["connection_state"], "connected")
        self.assertTrue(result["bridge_ready"])
        self.assertTrue(result["eval_supported"])
        self.assertEqual(result["supported_fields"], list(FIELD_ORDER))
        self.assertEqual(tuple(result["field_metadata"]), FIELD_ORDER)
        self.assertEqual(result["field_metadata"]["camera_rotation"]["keys"], ["pitch", "yaw", "roll"])
        self.assertEqual(result["units"], {"position": "cm", "rotation": "deg", "direction": "unit_vector"})

    def test_disconnected_status_is_explicit(self):
        result = SilverInfoService(MockInfoController(connected=False)).status()
        self.assertTrue(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["connection_state"], "unavailable")
        self.assertEqual(result["reason"], "mock_disconnected")
        self.assertFalse(result["bridge_ready"])

    def test_missing_eval_transport_blocks_availability(self):
        result = SilverInfoService(MockInfoController(eval_supported=False)).status()
        self.assertTrue(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "bridge_incompatible")


class InfoPoseTests(unittest.TestCase):
    def test_all_fields_are_returned_by_default(self):
        controller = MockInfoController()
        result = SilverInfoService(controller).pose()
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual(result["command"], "pose")
        self.assertEqual(result["requested_fields"], list(FIELD_ORDER))
        self.assertEqual(list(result["fields"]), list(FIELD_ORDER))
        self.assertEqual(result["missing_fields"], [])
        self.assertEqual(result["fields"]["character_location"]["value"], {"x": 1000.0, "y": 2000.0, "z": 300.0})
        self.assertEqual(result["fields"]["feet_location"]["value"], {"x": 1000.0, "y": 2000.0, "z": 204.0})
        self.assertEqual(result["fields"]["camera_rotation"]["value"], {"pitch": 5.0, "yaw": 90.5, "roll": 0.0})
        self.assertEqual(result["fields"]["camera_rotation"]["unit"], "deg")
        self.assertEqual(result["fields"]["character_direction"]["unit"], "unit_vector")
        self.assertEqual(result["units"]["position"], "cm")
        self.assertEqual(result["coordinate_space"], "unreal_world")
        self.assertEqual(result["rotation_order"], ["pitch", "yaw", "roll"])
        self.assertTrue(controller.requested[-1] == list(FIELD_ORDER))

    def test_requested_fields_only_are_returned_in_order(self):
        controller = MockInfoController()
        result = SilverInfoService(controller).pose(["camera_rotation", "character_location"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["requested_fields"], ["camera_rotation", "character_location"])
        self.assertEqual(list(result["fields"]), ["camera_rotation", "character_location"])
        self.assertEqual(controller.requested[-1], ["camera_rotation", "character_location"])

    def test_fields_accept_comma_string_and_all(self):
        service = SilverInfoService(MockInfoController())
        result = service.pose("feet_location,character_rotation")
        self.assertEqual(result["requested_fields"], ["feet_location", "character_rotation"])
        self.assertEqual(list(result["fields"]), ["feet_location", "character_rotation"])
        result_all = service.pose("all")
        self.assertEqual(result_all["requested_fields"], list(FIELD_ORDER))
        self.assertEqual(list(result_all["fields"]), list(FIELD_ORDER))

    def test_invalid_fields_do_not_reach_backend(self):
        controller = MockInfoController()
        for bad in ([], "", "nope", ["character_location", "nope"], ["all", "camera_rotation"], ["character_location", 1], ["character_location", ""]):
            with self.subTest(bad=bad):
                result = SilverInfoService(controller).pose(bad)
                self.assertFalse(result["ok"])
                self.assertFalse(result["available"])
                self.assertEqual(result["reason"], "invalid_fields")
                self.assertEqual(result["fields"], {})
                self.assertEqual(controller.pose_calls, 0)

    def test_partial_field_failure_is_reported_per_field(self):
        controller = MockInfoController(missing_fields={"camera_rotation"})
        result = SilverInfoService(controller).pose(["character_location", "camera_rotation"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["missing_fields"], ["camera_rotation"])
        self.assertTrue(result["fields"]["character_location"]["available"])
        self.assertFalse(result["fields"]["camera_rotation"]["available"])
        self.assertIsNone(result["fields"]["camera_rotation"]["value"])
        self.assertEqual(result["fields"]["camera_rotation"]["reason"], "field_unavailable")
        self.assertEqual(result["reason"], "field_unavailable")

    def test_role_manager_unavailable_marks_every_field_unavailable(self):
        result = SilverInfoService(MockInfoController(role_manager_available=False)).pose(["character_location", "camera_rotation"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "role_manager_unavailable")
        for entry in result["fields"].values():
            self.assertFalse(entry["available"])
            self.assertIsNone(entry["value"])
            self.assertEqual(entry["reason"], "role_manager_unavailable")
        self.assertEqual(result["missing_fields"], ["character_location", "camera_rotation"])

    def test_timeout_is_a_request_failure_with_null_values(self):
        controller = MockInfoController(timeout=True)
        result = SilverInfoService(controller).pose(["camera_rotation"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "timeout")
        self.assertIsNone(result["fields"]["camera_rotation"]["value"])
        self.assertEqual(result["missing_fields"], ["camera_rotation"])

    def test_backend_exception_maps_to_stable_reason(self):
        class BrokenBackend:
            backend_name = "broken"
            version = None

            def probe(self):
                raise RuntimeError("not used")

            def pose(self, fields):
                raise ConnectionError("bridge unavailable")

        result = SilverInfoService(BrokenBackend()).pose(["character_location"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "backend_error")
        self.assertEqual(result["fields"]["character_location"]["reason"], "backend_error")


class InfoManifestTests(unittest.TestCase):
    def test_manifest_and_tasks_declare_the_interface(self):
        import yaml

        manifest = yaml.safe_load((ROOT / "plans/silver_city/manifest.yaml").read_text(encoding="utf-8"))
        actions = {row["name"]: row for row in manifest["exports"]["actions"]}
        tasks = {row["id"]: row for row in manifest["exports"]["tasks"]}
        for name in ("silver_info_status", "silver_info_pose"):
            self.assertIn(name, actions)
            self.assertEqual(actions[name]["module"], "plans.silver_city.src.actions.info_actions")
            self.assertTrue(actions[name]["read_only"])
        self.assertIn("silver_info_status", tasks)
        self.assertIn("silver_info_pose", tasks)
        pose_task = yaml.safe_load(
            (ROOT / "plans/silver_city/tasks/silver_info_pose.yaml").read_text(encoding="utf-8")
        )
        self.assertEqual(pose_task["steps"]["pose"]["action"], "silver_info_pose")
        self.assertEqual(pose_task["meta"]["inputs"][0]["default"], "all")


class InfoJsonCliTests(unittest.TestCase):
    def test_json_request_parser(self):
        request = parse_json_request({"command": "pose", "fields": ["camera_rotation"]})
        self.assertEqual(request.command, "pose")
        self.assertEqual(request.fields, ["camera_rotation"])
        for bad in (None, {}, {"command": "nope"}):
            with self.assertRaises(ValueError):
                parse_json_request(bad)

    def test_cli_mock_pose_with_field_selection(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "tools/silver_info.py"), "--backend", "mock",
             "--compact", "pose", "--fields", "character_location,camera_rotation"],
            capture_output=True, text=True, timeout=20, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["requested_fields"], ["character_location", "camera_rotation"])
        self.assertEqual(list(payload["fields"]), ["character_location", "camera_rotation"])
        self.assertEqual(payload["fields"]["camera_rotation"]["value"]["yaw"], 90.5)

    def test_cli_mock_json_request(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "tools/silver_info.py"), "--backend", "mock",
             "--compact", "request", "--json", json.dumps({"command": "pose", "fields": ["feet_location"]})],
            capture_output=True, text=True, timeout=20, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["requested_fields"], ["feet_location"])
        self.assertEqual(payload["fields"]["feet_location"]["value"]["z"], 204.0)

    def test_cli_invalid_field_returns_failed_pose(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "tools/silver_info.py"), "--backend", "mock",
             "--compact", "pose", "--fields", "nope"],
            capture_output=True, text=True, timeout=20, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["reason"], "invalid_fields")


if __name__ == "__main__":
    unittest.main()
