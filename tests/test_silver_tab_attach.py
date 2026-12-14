"""持续绑定监督脚本的独立夹具测试。"""
import os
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
ATTACH = ROOT / "tools/silver_tab_attach.py"


@unittest.skipUnless(DLL.is_file() and FIXTURE.is_file(), "native hook fixture was not built")
class AttachSupervisorTests(unittest.TestCase):
    def test_supervisor_attaches_keeps_bridge_alive_and_logs(self):
        temp = Path(tempfile.mkdtemp(prefix="aura_tab_attach_"))
        self.addCleanup(shutil.rmtree, temp, True)
        state = temp / "state.txt"
        control = temp / "control.txt"
        control.write_text("", encoding="utf-8")
        proc = subprocess.Popen([str(FIXTURE), str(state), str(control)], cwd=str(temp))
        self.addCleanup(lambda: (proc.kill(), proc.wait(timeout=3)))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if state.exists() and "ticks=" in state.read_text(encoding="utf-8"):
                break
            time.sleep(0.03)
        else:
            self.fail("fixture did not start")

        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        completed = subprocess.run(
            [sys.executable, str(ATTACH), "--pid", str(proc.pid), "--dll", str(DLL),
             "--interval", "0.15", "--status-interval", "0.15", "--duration", "0.8",
             "--log-dir", str(temp / "logs")],
            capture_output=True, encoding="utf-8", errors="replace", text=True,
            timeout=20, env=env, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
        self.assertIn("Hook 已驻留", completed.stdout)
        logs = list((temp / "logs").glob("attach_*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("Hook 已驻留", logs[0].read_text(encoding="utf-8"))

        # The supervisor exited; the injected bridge must still be available.
        controller = HookTabController(pid=proc.pid, dll_path=DLL, timeout_ms=800,
                                       auto_inject=False)
        service = SilverTabService(controller)
        status = service.status()
        self.assertTrue(status["available"], status)
        switch = service.click_tab(2)
        self.assertTrue(switch["ok"], switch)
        self.assertTrue(switch["invoked"])


if __name__ == "__main__":
    unittest.main()
