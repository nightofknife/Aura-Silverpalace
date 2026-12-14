"""End-to-end tests for the unified pose interface through the Lua fixture."""
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from plans.silver_city.src.services.info_controller import (
    FIELD_ORDER,
    SilverInfoService,
)
from plans.silver_city.src.services.info_hook_backend import HookInfoController
from plans.silver_city.src.services.tab_hook_backend import _Win32

ROOT = Path(__file__).resolve().parents[1]
DLL = ROOT / "native/tab_hook/build/auratab.dll"
FIXTURE = ROOT / "native/tab_hook/build/silver_tab_fixture.exe"


def parse_state(text):
    result = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key] = value.strip()
    return result


@unittest.skipUnless(DLL.is_file() and FIXTURE.is_file(),
                     "native hook fixture was not built")
class InfoHookFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="aura_info_e2e_"))
        self.state = self.temp / "state.txt"
        self.control = self.temp / "control.txt"
        self.control.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(FIXTURE), str(self.state), str(self.control)],
            cwd=str(self.temp),
        )
        self.addCleanup(self.cleanup)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                if parse_state(self.state.read_text(encoding="utf-8")).get("ticks", "0") != "0":
                    break
            except OSError:
                pass
            time.sleep(0.03)
        else:
            self.fail("fixture did not start")
        _Win32().inject(self.proc.pid, DLL)
        self.controller = HookInfoController(pid=self.proc.pid, timeout_ms=800)
        self.service = SilverInfoService(self.controller)

    def cleanup(self):
        try:
            self.control.write_text("quit", encoding="utf-8")
            self.proc.wait(timeout=2)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=3)
        shutil.rmtree(self.temp, ignore_errors=True)

    def test_status_then_on_demand_pose(self):
        status = self.service.status()
        self.assertTrue(status["ok"])
        self.assertTrue(status["available"])
        self.assertEqual(status["connection_state"], "connected")
        self.assertTrue(status["eval_supported"])
        self.assertEqual(status["supported_fields"], list(FIELD_ORDER))

        result = self.service.pose(["character_location", "camera_rotation"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["requested_fields"], ["character_location", "camera_rotation"])
        self.assertEqual(list(result["fields"]), ["character_location", "camera_rotation"])
        self.assertEqual(
            result["fields"]["character_location"]["value"],
            {"x": 1001.5, "y": 2002.25, "z": 30.125},
        )
        self.assertEqual(
            result["fields"]["camera_rotation"]["value"],
            {"pitch": 5.0, "yaw": 90.5, "roll": 0.0},
        )
        self.assertEqual(result["fields"]["character_location"]["reference"], "character_capsule_center")
        self.assertEqual(result["fields"]["camera_rotation"]["unit"], "deg")

    def test_all_fields_and_feet_location(self):
        result = self.service.pose()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["requested_fields"], list(FIELD_ORDER))
        self.assertEqual(list(result["fields"]), list(FIELD_ORDER))
        self.assertEqual(
            result["fields"]["feet_location"]["value"],
            {"x": 1001.5, "y": 2002.25, "z": -65.875},
        )
        self.assertEqual(
            result["fields"]["character_rotation"]["value"],
            {"pitch": 0.0, "yaw": 90.0, "roll": 0.0},
        )
        self.assertEqual(
            result["fields"]["character_direction"]["value"],
            {"x": 0.0, "y": 1.0, "z": 0.0},
        )
        self.assertEqual(
            result["fields"]["camera_location"]["value"],
            {"x": 900.0, "y": 1900.0, "z": 320.0},
        )
        self.assertEqual(
            result["fields"]["camera_rotation"]["value"],
            {"pitch": 5.0, "yaw": 90.5, "roll": 0.0},
        )


if __name__ == "__main__":
    unittest.main()
