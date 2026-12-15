"""Offline tests for AuraHostApiV2::run_on_game_thread."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from plans.silver_city.src.services.tab_hook_backend import _PipeClient, _Win32

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "native/tab_hook/build/auratab.dll"
FIXTURE = ROOT / "native/tab_hook/build/silver_tab_fixture.exe"
PROBE = ROOT / "native/tab_hook/build/auratab_abi2_probe.dll"


def parse_state(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value.strip()
    return values


@unittest.skipUnless(
    HOST.is_file() and FIXTURE.is_file() and PROBE.is_file(),
    "native host/payload fixture or ABI v2 probe was not built",
)
class HostAbiV2FixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="aura_abi2_e2e_"))
        self.state = self.temp / "state.txt"
        self.control = self.temp / "control.txt"
        self.control.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(FIXTURE), str(self.state), str(self.control)], cwd=str(self.temp)
        )
        self.addCleanup(self.cleanup)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                if parse_state(self.state.read_text(encoding="utf-8")).get("ticks", "0") != "0":
                    break
            except OSError:
                pass
            time.sleep(0.02)
        _Win32().inject(self.proc.pid, HOST)
        self.wait_for_bridge()

    def cleanup(self):
        try:
            self.control.write_text("quit", encoding="utf-8")
            self.proc.wait(timeout=2)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=3)
        shutil.rmtree(self.temp, ignore_errors=True)

    def request(self, line: str) -> dict:
        return _PipeClient.request(self.proc.pid, line)

    def wait_for_bridge(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                payload = self.request("PING 500")
                if payload.get("bridge") is True and payload.get("payload"):
                    return payload
            except Exception:
                pass
            time.sleep(0.03)
        self.fail("resident host did not become ready")

    def test_run_on_game_thread_returns_callback_result(self):
        loaded = self.request(f"RELOAD {PROBE}")
        self.assertTrue(loaded.get("ok"), loaded)
        self.assertEqual(loaded["payload"]["id"], "abi2_probe")
        self.assertEqual(loaded["payload"]["capabilities"], 0)

        first = self.request("CALL")
        self.assertTrue(first.get("ok"), first)
        self.assertEqual(first["status"], 0)
        self.assertEqual(first["result"], 11)
        self.assertEqual(first["input_after"], 41)
        self.assertEqual(first["callback_value"], 40)
        self.assertEqual(first["callback_code"], 7)

        second = self.request("CALL")
        self.assertTrue(second.get("ok"), second)
        self.assertEqual(second["status"], 0)
        self.assertEqual(second["result"], 11)
        self.assertEqual(second["input_after"], 41)


if __name__ == "__main__":
    unittest.main()
