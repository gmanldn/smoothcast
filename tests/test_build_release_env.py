"""build_release.check_environment must turn odd PyInstaller versions into BuildError."""
from __future__ import annotations

import importlib.metadata
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_release as br  # noqa: E402


def _check(version):
    with mock.patch.object(importlib.metadata, "version", return_value=version):
        br.check_environment()


class PyInstallerVersionTests(unittest.TestCase):
    def test_unparsable_version_is_build_error(self):
        for bad in ("6.x.rc", "dev", ""):
            with self.subTest(bad=bad), self.assertRaises(br.BuildError):
                _check(bad)

    def test_old_version_refused(self):
        with self.assertRaisesRegex(br.BuildError, "6.21"):
            _check("6.20.0")

    def test_prerelease_suffix_on_component_is_parsed(self):
        # "6.21rc1" is new enough: must not fail the PyInstaller gate.
        try:
            _check("6.21rc1")
        except br.BuildError as exc:
            self.assertNotIn("PyInstaller", str(exc))


if __name__ == "__main__":
    unittest.main()
