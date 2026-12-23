"""Installation identity must stay tied to its checkout without changing parent imports."""
from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from install_fixture import identity_modules

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("install_summary_under_test", ROOT / "setup" / "install_summary.py")
assert SPEC is not None and SPEC.loader is not None
summary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(summary)


class InstallSummaryIsolationTests(unittest.TestCase):
    def test_two_installations_have_independent_build_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            original_path = list(sys.path)
            modules = identity_modules()
            original_modules = {Path(name).stem: sys.modules.get(Path(name).stem) for name in modules}
            for name, sha, stamp in (("first", "a" * 40, "2026-11-28 1234"),
                                     ("second", "b" * 40, "2026-11-29 2345")):
                root = Path(temp) / name
                src = root / "src"
                src.mkdir(parents=True)
                for module in modules:
                    shutil.copyfile(ROOT / "src" / module, src / module)
                (src / ".smoothcast-build").write_text(sha + "\n" + stamp + "\n", encoding="ascii")
                result = summary.facts(root)
                self.assertEqual(result["location"], str(root))
                self.assertEqual(result["commit"], sha[:12])
                self.assertEqual(result["commit_date"], stamp)
                self.assertRegex(result["version"], r"^v\d+\.\d+\.\d+$")
                self.assertRegex(result["name"], r"^[A-Za-z]+-[A-Za-z]+$")
                self.assertFalse((src / "__pycache__").exists())
            self.assertEqual(sys.path, original_path)
            for key, value in original_modules.items():
                self.assertIs(sys.modules.get(key), value)

    def test_missing_install_returns_unknown_without_failing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "missing"
            result = summary.facts(root)
            self.assertEqual(result["version"], "unknown")
            self.assertEqual(result["commit"], "unknown")

    def test_probe_timeout_is_nonfatal(self):
        with patch.object(summary.subprocess, "run", side_effect=summary.subprocess.TimeoutExpired("probe", 15)):
            self.assertEqual(summary.facts(ROOT)["version"], "unknown")


if __name__ == "__main__":
    unittest.main()
