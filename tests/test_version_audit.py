"""Gap-aware first-parent version audit (#2313)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CI = Path(__file__).resolve().parents[1] / "scripts/ci"
sys.path.insert(0, str(CI))
spec = importlib.util.spec_from_file_location("version_audit", CI / "version_audit.py")
audit_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_mod)


class ClassifyTests(unittest.TestCase):
    def test_clean_steps(self):
        c = audit_mod.classify
        self.assertIsNone(c((2, 5, 7), (2, 5, 8)))
        self.assertIsNone(c((2, 5, 7), (2, 6, 0)))
        self.assertIsNone(c((2, 5, 7), (3, 0, 0)))

    def test_findings(self):
        c = audit_mod.classify
        self.assertEqual(c((2, 5, 7), (2, 5, 7)), "unstamped")
        self.assertEqual(c((2, 5, 7), (2, 5, 6)), "regression")
        self.assertEqual(c((2, 5, 7), (2, 5, 9)), "gap")
        self.assertEqual(c((2, 5, 7), (2, 6, 3)), "gap")

    def test_audit_orders_and_reports(self):
        steps = [("a", (1, 0, 1)), ("b", (1, 0, 2)), ("c", (1, 0, 4)), ("d", (1, 0, 4))]
        self.assertEqual([f[:2] for f in audit_mod.audit(steps)],
                         [("gap", "c"), ("unstamped", "d")])


class GitTests(unittest.TestCase):
    def test_real_history_gap_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*a):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
                               cwd=tmp, check=True, capture_output=True)
            git("init", "-q")
            for patch in (1, 2, 4):
                Path(tmp, "src").mkdir(exist_ok=True)
                Path(tmp, "src/version.py").write_text(
                    f"MAJOR = 1\nMINOR = 0\nPATCH = {patch}\n")
                git("add", ".")
                git("commit", "-qm", f"p{patch}")
            cwd = Path.cwd()
            try:
                import os
                os.chdir(tmp)
                self.assertEqual(audit_mod.main(["--rev", "HEAD"]), 1)
                self.assertEqual(audit_mod.main(["--rev", "HEAD~1"]), 0)
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
