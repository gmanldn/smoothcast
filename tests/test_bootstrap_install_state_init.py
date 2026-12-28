from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import bootstrap  # noqa: E402


class InstallStateInitTests(unittest.TestCase):
    def test_creates_database_headless_under_isolated_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "XDG_DATA_HOME": tmp, "XDG_STATE_HOME": tmp,
                   "XDG_CONFIG_HOME": tmp, "LOCALAPPDATA": tmp, "APPDATA": tmp,
                   "PATH": ""}
            if not bootstrap.initialize_install_state(sys.executable, env):
                self.skipTest("running privileged or state dir unavailable")
            self.assertTrue(list(Path(tmp).rglob("install-state.sqlite3")))

    def test_failure_only_warns(self):
        failed = subprocess.CompletedProcess([], 1, "", "RuntimeError: refusing\n")
        with mock.patch.object(bootstrap.subprocess, "run", return_value=failed), \
                mock.patch.object(bootstrap, "say") as say:
            self.assertFalse(bootstrap.initialize_install_state("py"))
        self.assertIn("refusing", say.call_args[0][0])

    def test_missing_python_only_warns(self):
        with mock.patch.object(bootstrap.subprocess, "run", side_effect=OSError("nope")), \
                mock.patch.object(bootstrap, "say"):
            self.assertFalse(bootstrap.initialize_install_state("py"))


if __name__ == "__main__":
    unittest.main()
