import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.prepare_silver_city import enabled_config, temporary_accessibility


class StartupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ini = Path(directory.name) / "Engine.ini"
        self.backup = self.ini.with_name("Engine.ini.aura-backup")
        self.old = b"[Renderer]\r\nOption=1\r\n"
        self.ini.write_bytes(self.old)

    def test_success_restores_byte_for_byte(self):
        with temporary_accessibility(self.ini):
            self.assertEqual(self.backup.read_bytes(), self.old)
            self.assertIn(b"[ConsoleVariables]\r\nAccessibility.Enable=1\r\n", self.ini.read_bytes())
        self.assertEqual(self.ini.read_bytes(), self.old)
        self.assertFalse(self.backup.exists())

    def test_interruption_restores_original(self):
        with self.assertRaises(KeyboardInterrupt):
            with temporary_accessibility(self.ini):
                raise KeyboardInterrupt
        self.assertEqual(self.ini.read_bytes(), self.old)
        self.assertFalse(self.backup.exists())

    def test_section_and_preexisting_setting(self):
        raw = b"[ConsoleVariables]\nA=2\n"
        enabled = enabled_config(raw)
        self.assertEqual(enabled, b"[ConsoleVariables]\nAccessibility.Enable=1\nA=2\n")
        self.assertEqual(enabled_config(enabled), enabled)
        with self.assertRaises(ValueError):
            enabled_config(raw + b"Accessibility.Enable=0\n")

    def test_external_edits_not_overwritten(self):
        with self.assertRaises(RuntimeError):
            with temporary_accessibility(self.ini):
                self.ini.write_bytes(b"external change")
        self.assertEqual(self.ini.read_bytes(), b"external change")
        self.assertEqual(self.backup.read_bytes(), self.old)
        with self.assertRaises(FileExistsError):
            with temporary_accessibility(self.ini):
                self.fail("existing backup must be preserved")
