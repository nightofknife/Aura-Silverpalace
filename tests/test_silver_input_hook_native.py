"""End-to-end tests for the raw LOOK/MOVE/CLEAR bridge commands."""
import os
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
DLL = Path(os.environ.get("AURA_TAB_HOOK_DLL", str(ROOT / "native/tab_hook/build/auratab.dll")))
FIXTURE = Path(
    os.environ.get(
        "AURA_TAB_HOOK_FIXTURE",
        str(ROOT / "native/tab_hook/build/silver_tab_fixture.exe"),
    )
)


def parse_state(text):
    result = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key] = value.strip()
    return result


@unittest.skipUnless(DLL.is_file() and FIXTURE.is_file(), "native hook fixture was not built")
class RawInputBridgeFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="aura_input_e2e_"))
        self.state = self.temp / "state.txt"
        self.control = self.temp / "control.txt"
        self.control.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(FIXTURE), str(self.state), str(self.control)],
            cwd=str(self.temp),
        )
        self.addCleanup(self.cleanup)
        if not self.wait_state(lambda s: s.get("ticks", "0") != "0"):
            self.fail("fixture did not start")
        _Win32().inject(self.proc.pid, DLL)
        self.pong = self.wait_for_bridge()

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
        current = None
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
        last_error = None
        while time.monotonic() < deadline:
            try:
                pong = self.request("PING 500")
                if pong.get("bridge") is True:
                    return pong
            except BridgeUnavailable as exc:
                last_error = exc
            time.sleep(0.03)
        self.fail(f"bridge did not become ready: {last_error}")

    def request(self, line):
        return _PipeClient.request(self.proc.pid, line)

    def assert_applied(self, response):
        self.assertTrue(response.get("ok"), response)
        self.assertIn("command", response)
        self.assertIn("applied", response)
        self.assertGreaterEqual(response.get("elapsed_ms", -1), 0)

    def test_ping_advertises_input_protocol(self):
        self.assertEqual(self.pong.get("protocol"), 3)
        self.assertTrue(self.pong.get("bridge"))
        self.assertTrue(self.pong.get("eval"))
        self.assertTrue(self.pong.get("input"))

    def test_look_calls_simulate_look_input(self):
        response = self.request("LOOK 0.25 -0.5 1 1500")
        self.assert_applied(response)
        self.assertEqual(response["command"], "look")
        self.assertEqual(
            response["applied"],
            {"pitch": 0.25, "yaw": -0.5, "override": True},
        )
        state = self.wait_state(
            lambda s: s.get("input_look_calls") == "1"
            and s.get("input_last_pitch") == "0.25"
            and s.get("input_last_yaw") == "-0.5"
            and s.get("input_last_look_override") == "true"
        )
        self.assertIsNotNone(state)
        self.assertEqual(state.get("input_move_calls"), "0")

        response = self.request("LOOK -1 1 0 1500")
        self.assert_applied(response)
        self.assertEqual(
            response["applied"],
            {"pitch": -1.0, "yaw": 1.0, "override": False},
        )
        state = self.wait_state(
            lambda s: s.get("input_look_calls") == "2"
            and s.get("input_last_pitch") == "-1"
            and s.get("input_last_yaw") == "1"
            and s.get("input_last_look_override") == "false"
        )
        self.assertIsNotNone(state)

    def test_move_calls_simulate_move_input(self):
        response = self.request("MOVE 0.75 -0.25 1 1500")
        self.assert_applied(response)
        self.assertEqual(response["command"], "move")
        self.assertEqual(
            response["applied"],
            {"right": 0.75, "forward": -0.25, "override": True},
        )
        state = self.wait_state(
            lambda s: s.get("input_move_calls") == "1"
            and s.get("input_last_right") == "0.75"
            and s.get("input_last_forward") == "-0.25"
            and s.get("input_last_move_override") == "true"
        )
        self.assertIsNotNone(state)
        self.assertEqual(state.get("input_look_calls"), "0")

    def test_clear_zeroes_look_and_move_inputs(self):
        response = self.request("CLEAR 1 1500")
        self.assert_applied(response)
        self.assertEqual(response["command"], "clear")
        self.assertEqual(
            response["applied"],
            {
                "look": {"pitch": 0, "yaw": 0},
                "move": {"right": 0, "forward": 0},
                "override": True,
            },
        )
        state = self.wait_state(
            lambda s: s.get("input_look_calls") == "1"
            and s.get("input_move_calls") == "1"
            and s.get("input_last_pitch") == "0"
            and s.get("input_last_yaw") == "0"
            and s.get("input_last_right") == "0"
            and s.get("input_last_forward") == "0"
            and s.get("input_last_look_override") == "true"
            and s.get("input_last_move_override") == "true"
        )
        self.assertIsNotNone(state)

    def test_invalid_arguments_do_not_call_game(self):
        invalid_lines = [
            "LOOK 1.1 0 1 1500",
            "MOVE 0 -1.01 1 1500",
            "LOOK nan 0 1 1500",
            "MOVE 0 0 2 1500",
            "LOOK 0 0 1",
            "LOOK 0 0 1 1500 extra",
            "CLEAR 1",
            "CLEAR 2 1500",
            "LOOK 0 0 1 0",
        ]
        for line in invalid_lines:
            with self.subTest(line=line):
                response = self.request(line)
                self.assertFalse(response.get("ok"), response)
                self.assertEqual(response.get("reason"), "invalid_args", response)
        time.sleep(0.1)
        state = self.read_state()
        self.assertEqual(state.get("input_look_calls"), "0")
        self.assertEqual(state.get("input_move_calls"), "0")

    def test_timeout_does_not_retry_after_resume(self):
        response = self.request("LOOK 0.1 0 1 1500")
        self.assert_applied(response)
        state = self.wait_state(lambda s: s.get("input_look_calls") == "1")
        self.assertIsNotNone(state)

        self.control.write_text("pause", encoding="utf-8")
        self.assertIsNotNone(self.wait_state(lambda s: s.get("paused") == "true"))
        response = self.request("MOVE 0 0.5 1 300")
        self.assertFalse(response.get("ok"), response)
        self.assertEqual(response.get("reason"), "timeout", response)

        self.control.write_text("resume", encoding="utf-8")
        self.assertIsNotNone(self.wait_state(lambda s: s.get("paused") == "false"))
        time.sleep(0.25)
        final_state = self.read_state()
        self.assertEqual(final_state.get("input_look_calls"), "1")
        self.assertEqual(final_state.get("input_move_calls"), "0")


if __name__ == "__main__":
    unittest.main()
