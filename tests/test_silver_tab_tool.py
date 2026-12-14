"""离线验证 SimulateClickTab 工具契约；不需要游戏或原生 DLL。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from plans.silver_city.src.services.tab_controller import (
    GUIDE_PAGE,
    TOOLBAR_PAGE,
    MockTabController,
    SilverTabService,
    parse_json_request,
)

ROOT = Path(__file__).resolve().parents[1]


class TabQueryTests(unittest.TestCase):
    def test_status_returns_required_fields(self):
        result = SilverTabService(MockTabController()).status()
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual(result["version"], "1.0.0.25")
        self.assertEqual(result["connection_state"], "connected")
        self.assertEqual(result["current_page"], GUIDE_PAGE)
        self.assertEqual(result["method"], "SimulateClickTab")
        self.assertEqual(result["selected_field"], "TabSelectIndex")
        self.assertEqual(result["tab_count"], 2)
        self.assertEqual(result["selected_index"], 1)
        self.assertEqual(result["backend"], "mock")

    def test_tabs_exposes_two_visible_entries(self):
        result = SilverTabService(MockTabController()).tabs()
        self.assertEqual(len(result["tabs"]), 2)
        self.assertEqual([row["index"] for row in result["tabs"]], [1, 2])
        self.assertEqual([row["selected"] for row in result["tabs"]], [True, False])
        self.assertEqual([row["visible"] for row in result["tabs"]], [True, True])

    def test_general_toolbar_uses_select_index(self):
        result = SilverTabService(MockTabController(page=TOOLBAR_PAGE)).status()
        self.assertEqual(result["method"], "SimulateClickTab")
        self.assertEqual(result["selected_field"], "SelectIndex")

    def test_disconnected_backend_is_explicit(self):
        result = SilverTabService(MockTabController(connected=False)).status()
        self.assertTrue(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual(result["connection_state"], "disconnected")
        self.assertIsNone(result["tab_count"])
        self.assertIsNone(result["selected_index"])
        self.assertEqual(result["reason"], "mock_disconnected")


class ClickReceiptTests(unittest.TestCase):
    def click(self, controller, index):
        return SilverTabService(controller).click_tab(index)

    def test_normal_switch_is_invoked_once_and_changes_selection(self):
        controller = MockTabController()
        result = self.click(controller, 2)
        self.assertTrue(result["ok"])
        self.assertEqual(controller.invocation_count, 1)
        self.assertEqual(controller.click_request_count, 1)
        self.assertEqual(controller.selected_index, 2)
        self.assertEqual(result["requested_index"], 2)
        self.assertEqual(result["before_index"], 1)
        self.assertEqual(result["after_index"], 2)
        self.assertTrue(result["invoked"])
        self.assertTrue(result["event_triggered"])
        self.assertTrue(result["selection_changed"])
        self.assertIsNone(result["error_reason"])
        self.assertIsInstance(result["elapsed_ms"], float)
        self.assertGreaterEqual(result["elapsed_ms"], 0.0)

    def test_same_item_is_rejected_before_invocation(self):
        controller = MockTabController()
        result = self.click(controller, 1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "same_item")
        self.assertFalse(result["invoked"])
        self.assertFalse(result["event_triggered"])
        self.assertFalse(result["selection_changed"])
        self.assertEqual((result["before_index"], result["after_index"]), (1, 1))
        self.assertEqual(controller.invocation_count, 0)
        self.assertEqual(controller.click_request_count, 1)

    def test_out_of_range_is_rejected_before_invocation(self):
        controller = MockTabController()
        result = self.click(controller, 3)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "out_of_range")
        self.assertFalse(result["invoked"])
        self.assertEqual(controller.invocation_count, 0)
        self.assertEqual(controller.click_request_count, 1)

    def test_missing_entry_is_rejected_before_invocation(self):
        controller = MockTabController(missing_indices={2})
        self.assertFalse(controller.probe(include_tabs=True)["tabs"][1]["visible"])
        result = self.click(controller, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "entry_missing")
        self.assertFalse(result["invoked"])
        self.assertEqual(controller.invocation_count, 0)
        self.assertEqual(controller.click_request_count, 1)

    def test_timeout_has_unknown_state_and_no_retry(self):
        controller = MockTabController(click_timeout=True)
        result = self.click(controller, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "timeout")
        self.assertIsNone(result["invoked"])
        self.assertIsNone(result["before_index"])
        self.assertIsNone(result["after_index"])
        self.assertIsNone(result["event_triggered"])
        self.assertIsNone(result["selection_changed"])
        self.assertEqual(controller.invocation_count, 0)
        self.assertEqual(controller.click_request_count, 1)

    def test_invoked_without_selection_change_is_not_success(self):
        controller = MockTabController(handle_events=False)
        result = self.click(controller, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(controller.invocation_count, 1)
        self.assertTrue(result["invoked"])
        self.assertFalse(result["event_triggered"])
        self.assertFalse(result["selection_changed"])
        self.assertEqual(result["error_reason"], "selection_unchanged")
        self.assertEqual(result["after_index"], 1)

    def test_invalid_index_never_reaches_backend(self):
        for bad in (0, -1, "2", True, 2.5, None):
            with self.subTest(bad=bad):
                controller = MockTabController()
                result = self.click(controller, bad)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_reason"], "invalid_index")
                self.assertFalse(result["invoked"])
                self.assertIsNone(result["before_index"])
                self.assertIsNone(result["after_index"])
                self.assertEqual(controller.click_request_count, 0)
                self.assertEqual(controller.invocation_count, 0)

    def test_unavailable_page_has_null_observations(self):
        controller = MockTabController(page="unknown")
        result = self.click(controller, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "page_unavailable")
        self.assertFalse(result["invoked"])
        self.assertIsNone(result["before_index"])
        self.assertIsNone(result["after_index"])
        self.assertIsNone(result["event_triggered"])
        self.assertEqual(controller.invocation_count, 0)


class JsonIntegrationTests(unittest.TestCase):
    def test_request_parser(self):
        request = parse_json_request({"command": "click-tab", "index": 2})
        self.assertEqual((request.command, request.index), ("click-tab", 2))
        for bad in (None, {}, {"command": "nope"}, {"command": "click-tab"}):
            with self.assertRaises(ValueError):
                parse_json_request(bad)

    def test_cli_mock_json_switch(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "tools/silver_tab.py"), "--backend", "mock",
             "request", "--json", json.dumps({"command": "click-tab", "index": 2})],
            capture_output=True, text=True, timeout=20, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual((payload["before_index"], payload["after_index"]), (1, 2))
        self.assertTrue(payload["invoked"])

    def test_cli_mock_rejection_exit_code_and_receipt(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "tools/silver_tab.py"), "--backend", "mock",
             "click-tab", "--index", "1"],
            capture_output=True, text=True, timeout=20, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["error_reason"], "same_item")
        self.assertFalse(payload["invoked"])


if __name__ == "__main__":
    unittest.main()
