"""End-to-end tests for generic ELogicKey press/release commands."""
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
PAYLOAD = ROOT / "native/tab_hook/build/auratab_payload.dll"
FIXTURE = ROOT / "native/tab_hook/build/silver_tab_fixture.exe"


def parse_state(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value.strip()
    return values


@unittest.skipUnless(
    HOST.is_file() and PAYLOAD.is_file() and FIXTURE.is_file(),
    "native host/payload fixture was not built",
)
class LogicKeyFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="aura_key_e2e_"))
        self.state = self.temp / "state.txt"
        self.control = self.temp / "control.txt"
        self.control.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(FIXTURE), str(self.state), str(self.control)], cwd=str(self.temp)
        )
        self.addCleanup(self.cleanup)
        if not self.wait_state(lambda current: current.get("ticks", "0") != "0"):
            self.fail("fixture did not start")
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

    def request(self, line: str) -> dict:
        return _PipeClient.request(self.proc.pid, line)

    def test_key_click_uses_named_and_numeric_logic_keys(self):
        response = self.request("KEY_CLICK LK_Key_Mouse0 80 1200")
        self.assertTrue(response.get("ok"), response)
        self.assertEqual(response.get("command"), "key_click")
        self.assertEqual(response.get("key"), "LK_Key_Mouse0")
        self.assertTrue(response.get("pressed"))
        self.assertTrue(response.get("released"))
        self.assertEqual(response.get("hold_ms"), 80)
        state = self.wait_state(
            lambda current: current.get("input_logic_key_calls") == "2"
            and current.get("input_logic_key_log")
            == "504:1:1:false:1;504:1:1:true:2;"
        )
        self.assertIsNotNone(state, self.read_state())

        response = self.request("KEY_CLICK LK_Key_PageDown 0 1200")
        self.assertTrue(response.get("ok"), response)
        state = self.wait_state(
            lambda current: current.get("input_logic_key_calls") == "4"
            and current.get("input_logic_key_log", "").endswith(
                "507:1:1:false:1;507:1:1:true:2;"
            )
        )
        self.assertIsNotNone(state, self.read_state())

        response = self.request("KEY_CLICK 501 0 1200")
        self.assertTrue(response.get("ok"), response)
        state = self.wait_state(
            lambda current: current.get("input_logic_key_calls") == "6"
            and current.get("input_logic_key_log", "").endswith(
                "501:1:1:false:1;501:1:1:true:2;"
            )
        )
        self.assertIsNotNone(state, self.read_state())

    def test_key_click_defaults_and_explicit_release(self):
        response = self.request("KEY_CLICK LK_Key_Q")
        self.assertTrue(response.get("ok"), response)
        self.assertEqual(response.get("hold_ms"), 60)
        state = self.wait_state(
            lambda current: current.get("input_logic_key_log")
            == "501:1:1:false:1;501:1:1:true:2;"
        )
        self.assertIsNotNone(state, self.read_state())

        response = self.request("KEY_RELEASE LK_Key_Mouse1 1200")
        self.assertTrue(response.get("ok"), response)
        self.assertEqual(response.get("command"), "key_release")
        self.assertTrue(response.get("released"))
        state = self.wait_state(
            lambda current: current.get("input_logic_key_log", "").endswith(
                "505:1:1:true:2;"
            )
        )
        self.assertIsNotNone(state, self.read_state())

    def test_invalid_key_and_arguments_do_not_press(self):
        before = self.wait_state(lambda current: "input_logic_key_calls" in current)
        self.assertIsNotNone(before)
        response = self.request("KEY_CLICK LK_NotAnEnum 0 1200")
        self.assertFalse(response.get("ok"), response)
        self.assertEqual(response.get("reason"), "unknown_logic_key")
        self.assertFalse(response.get("pressed"))
        current = self.wait_state(lambda state: "input_logic_key_calls" in state)
        self.assertEqual(current.get("input_logic_key_calls"),
                         before.get("input_logic_key_calls"))

        response = self.request("KEY_CLICK LK_Key_Q nope")
        self.assertFalse(response.get("ok"), response)
        self.assertEqual(response.get("reason"), "invalid_args")
        current = self.wait_state(lambda state: "input_logic_key_calls" in state)
        self.assertEqual(current.get("input_logic_key_calls"),
                         before.get("input_logic_key_calls"))


if __name__ == "__main__":
    unittest.main()
