"""Wine lifecycle guard tests; never start Wine or a real desktop from pytest."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import smoke_wine_msi as wine  # noqa: E402


class WineGuardTests(unittest.TestCase):
    def test_requires_hosted_linux_and_full_sha(self):
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
               "RUNNER_OS": "Linux", "SMOOTHCAST_TEST_CONTEXT": "1",
               "DISPLAY": ":99", "GITHUB_SHA": "a" * 40}
        with patch.object(sys, "platform", "linux"):
            wine.require_hosted(env)
            for key in env:
                with self.subTest(key=key), self.assertRaises(wine.InstallerError):
                    wine.require_hosted({k: v for k, v in env.items() if k != key})

    def test_rejects_nonzero_exit(self):
        with patch.object(wine.subprocess, "run") as call:
            call.return_value.returncode = 1
            call.return_value.stderr = "failed"
            with self.assertRaises(wine.InstallerError):
                wine.run(["wine", "msiexec"], {}, Path("."))

    def test_rejects_appdata_outside_prefix(self):
        with patch.object(wine, "run", side_effect=["C:\\Users\\x", "/outside"]):
            with self.assertRaises(wine.InstallerError):
                wine.appdata("APPDATA", {"WINEPREFIX": "/private/prefix"}, Path("."))


if __name__ == "__main__":
    unittest.main()
