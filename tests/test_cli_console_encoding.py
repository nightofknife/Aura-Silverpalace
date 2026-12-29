"""CLI JSON output must survive legacy Windows console code pages."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows console encoding regression")
class CliConsoleEncodingTests(unittest.TestCase):
    def test_task_listing_is_valid_json_with_gbk_console(self):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "gbk"
        env.pop("PYTHONUTF8", None)
        result = subprocess.run(
            [sys.executable, "cli.py", "tasks", "silver_city"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="backslashreplace",
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertIsInstance(rows, list)
        self.assertTrue(any(row.get("task_ref") for row in rows))


if __name__ == "__main__":
    unittest.main()
