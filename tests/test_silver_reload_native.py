"""Offline hot-reload tests for the resident host / replaceable payload split."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from plans.silver_city.src.services.tab_hook_backend import (
    BridgeUnavailable,
    _PipeClient,
    _Win32,
)

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "native/tab_hook/build/auratab.dll"
FIXTURE = ROOT / "native/tab_hook/build/silver_tab_fixture.exe"
DEFAULT_PAYLOAD = ROOT / "native/tab_hook/build/auratab_payload.dll"
ALT_PAYLOAD = ROOT / "native/tab_hook/build/auratab_payload_alt.dll"


def parse_state(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value.strip()
    return values


@unittest.skipUnless(
    HOST.is_file() and FIXTURE.is_file() and DEFAULT_PAYLOAD.is_file() and ALT_PAYLOAD.is_file(),
    "native host/payload fixture was not built",
)
class HotReloadFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="aura_reload_e2e_"))
        self.state = self.temp / "state.txt"
        self.control = self.temp / "control.txt"
        self.control.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(FIXTURE), str(self.state), str(self.control)], cwd=str(self.temp)
        )
        self.addCleanup(self.cleanup)
        if not self.wait_state(lambda state: state.get("ticks", "0") != "0"):
            self.fail("fixture did not start")
        _Win32().inject(self.proc.pid, HOST)
        self.pong = self.wait_for_bridge()
        self.assertEqual(self.pong.get("payload", {}).get("id"), "silver_city")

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
                last_error = exc
                time.sleep(0.01)
        raise last_error

    def wait_state(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                current = self.read_state()
            except OSError:
                current = None
            if current is not None and predicate(current):
                return current
            time.sleep(0.03)
        return None

    def request(self, line: str) -> dict:
        return _PipeClient.request(self.proc.pid, line)

    def wait_for_bridge(self):
        deadline = time.monotonic() + 5
        last_error = None
        while time.monotonic() < deadline:
            try:
                payload = self.request("PING 500")
                if payload.get("bridge") is True and payload.get("payload"):
                    return payload
            except BridgeUnavailable as exc:
                last_error = exc
            time.sleep(0.03)
        self.fail(f"resident host did not become ready: {last_error}")

    def test_reload_switches_payload_and_keeps_commands_working(self):
        status = self.request("STATUS")
        self.assertTrue(status["ok"], status)
        self.assertEqual(status["payload"]["build"], "dev")
        self.assertEqual(status["payload"]["loader"], "loadlibrary")
        first_generation = status["generation"]

        tab = self.request("Q 1500")
        self.assertTrue(tab["available"], tab)
        self.assertEqual((tab["tab_count"], tab["selected_index"]), (2, 1))

        result = self.request(f"RELOAD {ALT_PAYLOAD}")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["previous"]["build"], "dev")
        self.assertEqual(result["payload"]["build"], "alt")
        self.assertEqual(result["payload"]["loader"], "loadlibrary")
        self.assertGreater(result["generation"], first_generation)

        status = self.request("STATUS")
        self.assertEqual(status["payload"]["build"], "alt")
        self.assertEqual(self.request("Q 1500")["tab_count"], 2)

        switched = self.request("RELOAD manual " + str(DEFAULT_PAYLOAD))
        self.assertTrue(switched["ok"], switched)
        self.assertEqual(switched["payload"]["loader"], "manual")
        self.assertEqual(switched["payload"]["build"], "dev")
        status = self.request("STATUS")
        self.assertEqual(status["payload"]["loader"], "manual")
        self.assertTrue(status["lua_ready"])

        moved = self.request("LOOK 0.25 -0.5 1 1500")
        self.assertTrue(moved["ok"], moved)
        state = self.wait_state(
            lambda current: current.get("input_look_calls") == "1"
            and current.get("input_last_pitch") == "0.25"
            and current.get("input_last_yaw") == "-0.5"
        )
        self.assertIsNotNone(state)
        self.assertEqual(self.request("Q 1500")["tab_count"], 2)

    def test_failed_reload_keeps_previous_payload_active(self):
        before = self.request("STATUS")
        bad = self.temp / "not-a-payload.dll"
        bad.write_bytes(b"this is not a PE image")
        result = self.request(f"RELOAD {bad}")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["payload"]["build"], before["payload"]["build"])
        self.assertEqual(result["generation"], before["generation"])
        after = self.request("STATUS")
        self.assertEqual(after["generation"], before["generation"])
        self.assertEqual(after["payload"], before["payload"])
        self.assertEqual(self.request("Q 1500")["tab_count"], 2)

    def test_unknown_payload_export_is_rejected(self):
        before = self.request("STATUS")
        result = self.request(f"RELOAD {HOST}")
        self.assertFalse(result["ok"], result)
        after = self.request("STATUS")
        self.assertEqual(after["generation"], before["generation"])
        self.assertEqual(self.request("Q 1500")["tab_count"], 2)


if __name__ == "__main__":
    unittest.main()
