"""注入 + Lua Hook 的独立夹具端到端测试（不启动、不连接游戏客户端）。"""
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from plans.silver_city.src.services.tab_controller import SilverTabService
from plans.silver_city.src.services.tab_hook_backend import HookTabController

ROOT = Path(__file__).resolve().parents[1]
DLL = ROOT / "native/tab_hook/build/auratab.dll"
FIXTURE = ROOT / "native/tab_hook/build/silver_tab_fixture.exe"
PATTERN_FIXTURE = ROOT / "native/tab_hook/build/silver_tab_fixture_pattern.exe"


def parse_state(text):
    result = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key] = value.strip()
    return result


@unittest.skipUnless(DLL.is_file() and FIXTURE.is_file(),
                     "native hook fixture was not built")
class HookFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="aura_tab_e2e_"))
        self.state = self.temp / "state.txt"
        self.control = self.temp / "control.txt"
        self.control.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(FIXTURE), str(self.state), str(self.control)],
            cwd=str(self.temp),
        )
        self.addCleanup(self.cleanup)
        self.assertTrue(self.wait_state(lambda s: s.get("ticks", "0") != "0"), "fixture did not start")
        self.controller = HookTabController(pid=self.proc.pid, dll_path=DLL, timeout_ms=500)
        self.service = SilverTabService(self.controller)
        status = self.service.status()
        self.assertTrue(status["available"], status)
        self.assertEqual(status["connection_state"], "connected")

    def cleanup(self):
        try:
            self.control.write_text("quit", encoding="utf-8")
            self.proc.wait(timeout=2)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=3)
        shutil.rmtree(self.temp, ignore_errors=True)

    def read_state(self):
        last_error = None
        for _ in range(20):
            try:
                return parse_state(self.state.read_text(encoding="utf-8"))
            except OSError as exc:
                # The fixture replaces its state file by rename every tick.
                last_error = exc
                time.sleep(0.01)
        raise last_error

    def wait_state(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                current = self.read_state()
            except OSError:
                # The fixture replaces its state file by rename every tick.
                current = None
            if current is not None and predicate(current):
                return current
            time.sleep(0.03)
        return None

    def test_status_tabs_and_normal_switch(self):
        status = self.service.status()
        self.assertEqual(status["version"], "1.0.0.25")
        self.assertEqual((status["current_page"], status["selected_field"]), ("detective_guide", "TabSelectIndex"))
        self.assertEqual((status["tab_count"], status["selected_index"]), (2, 1))
        tabs = self.service.tabs()
        self.assertEqual([row["visible"] for row in tabs["tabs"]], [True, True])
        self.assertEqual([row["selected"] for row in tabs["tabs"]], [True, False])

        result = self.service.click_tab(2)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["before_index"], result["after_index"]), (1, 2))
        self.assertTrue(result["invoked"])
        self.assertTrue(result["event_triggered"])
        self.assertTrue(result["selection_changed"])
        self.assertIsNone(result["error_reason"])
        state = self.wait_state(lambda s: s.get("selected") == "2" and s.get("invocations") == "1")
        self.assertIsNotNone(state)

        same = self.service.click_tab(2)
        self.assertFalse(same["ok"])
        self.assertEqual(same["error_reason"], "same_item")
        self.assertFalse(same["invoked"])
        self.assertEqual((same["before_index"], same["after_index"]), (2, 2))
        time.sleep(0.15)
        self.assertEqual(self.read_state()["invocations"], "1")

    def test_out_of_range_never_invokes(self):
        result = self.service.click_tab(3)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "out_of_range")
        self.assertFalse(result["invoked"])
        self.assertEqual((result["before_index"], result["after_index"]), (1, 1))
        time.sleep(0.15)
        self.assertEqual(self.read_state()["invocations"], "0")
        self.assertEqual(self.read_state()["selected"], "1")

    def test_missing_entry_never_invokes(self):
        self.control.write_text("missing 2", encoding="utf-8")
        self.assertIsNotNone(self.wait_state(lambda s: s.get("missing2") == "true"))
        self.assertEqual(self.service.tabs()["tabs"][1]["visible"], False)
        result = self.service.click_tab(2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "entry_missing")
        self.assertFalse(result["invoked"])
        time.sleep(0.15)
        self.assertEqual(self.read_state()["invocations"], "0")

    def test_timeout_does_not_retry_after_resume(self):
        self.control.write_text("pause", encoding="utf-8")
        self.assertIsNotNone(self.wait_state(lambda s: s.get("paused") == "true"))
        result = self.service.click_tab(2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_reason"], "timeout")
        self.assertFalse(result["invoked"])
        self.assertIsNone(result["before_index"])
        self.assertIsNone(result["after_index"])
        self.assertIsNone(result["event_triggered"])
        self.assertIsNone(result["selection_changed"])
        self.assertEqual(self.read_state()["invocations"], "0")

        self.control.write_text("resume", encoding="utf-8")
        self.assertIsNotNone(self.wait_state(lambda s: s.get("paused") == "false"))
        time.sleep(0.3)
        final = self.read_state()
        self.assertEqual(final["selected"], "1")
        self.assertEqual(final["invocations"], "0")


@unittest.skipUnless(DLL.is_file() and PATTERN_FIXTURE.is_file(),
                     "pattern fallback fixture was not built")
class HookPatternFallbackTests(unittest.TestCase):
    def test_pattern_resolution_and_switch(self):
        temp = Path(tempfile.mkdtemp(prefix="aura_tab_pattern_"))
        self.addCleanup(shutil.rmtree, temp, True)
        state = temp / "state.txt"
        control = temp / "control.txt"
        control.write_text("", encoding="utf-8")
        proc = subprocess.Popen([str(PATTERN_FIXTURE), str(state), str(control)], cwd=str(temp))
        self.addCleanup(lambda: (proc.kill(), proc.wait(timeout=3)))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if state.exists() and "ticks=" in state.read_text(encoding="utf-8"):
                break
            time.sleep(0.03)
        else:
            self.fail("pattern fixture did not start")
        service = SilverTabService(HookTabController(pid=proc.pid, dll_path=DLL, timeout_ms=800))
        status = service.status()
        self.assertTrue(status["available"], status)
        self.assertEqual(status["reason"], None)
        result = service.click_tab(2)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["before_index"], result["after_index"]), (1, 2))
        self.assertTrue(result["invoked"])


@unittest.skipUnless(DLL.is_file(), "native hook DLL was not built")
class HookUnavailableTests(unittest.TestCase):
    def test_process_without_lua_reports_unavailable(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (proc.kill(), proc.wait(timeout=3)))
        controller = HookTabController(pid=proc.pid, dll_path=DLL, timeout_ms=300,
                                       pipe_check_timeout_ms=2500)
        service = SilverTabService(controller)
        status = service.status()
        self.assertTrue(status["ok"])
        self.assertFalse(status["available"])
        self.assertEqual(status["connection_state"], "unavailable")
        self.assertEqual(status["reason"], "lua_runtime_unavailable")
        self.assertEqual(status["current_page"], "unknown")
        self.assertIsNone(status["tab_count"])
        self.assertIsNone(status["selected_index"])
        click = service.click_tab(2)
        self.assertFalse(click["ok"])
        self.assertFalse(click["invoked"])
        self.assertIn(click["error_reason"], {"unavailable", "lua_runtime_unavailable"})
        self.assertEqual(click["connection_state"], "unavailable")


if __name__ == "__main__":
    unittest.main()
