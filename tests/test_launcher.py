from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LauncherSafetyTests(unittest.TestCase):
    def test_launcher_never_elevates_the_user_writable_project(self) -> None:
        launcher = (ROOT / "scripts" / "launch.ps1").read_text(encoding="utf-8")
        batch = (ROOT / "WinFan.bat").read_text(encoding="utf-8")
        combined = f"{launcher}\n{batch}".lower()

        self.assertNotIn("-verb runas", combined)
        self.assertNotIn("[switch]$elevated", combined)
        self.assertIn("test-isadministrator", launcher.lower())
        self.assertIn("refuses to run elevated", launcher.lower())
        self.assertIn("-m winfan", launcher.lower())

    def test_launcher_validates_the_documented_python_floor(self) -> None:
        launcher = (ROOT / "scripts" / "launch.ps1").read_text(encoding="utf-8")

        self.assertIn("test-compatiblepython", launcher.lower())
        self.assertIn("sys.version_info >= (3, 10)", launcher)


if __name__ == "__main__":
    unittest.main()
