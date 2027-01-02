"""A stuck installer check must stop itself, stop only its own processes and leave evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

CI = Path(__file__).resolve().parents[1] / "scripts" / "ci"
sys.path.insert(0, str(CI))
import stage_watchdog

try:
    import psutil
except ImportError:
    psutil = None

# The case a subprocess timeout cannot end on Windows: a grandchild keeps the output pipe open.
STUCK_CHILD = """
    import subprocess, sys
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); time.sleep(120)"
    with stages.stage("cast a film", 3):
        subprocess.run([sys.executable, "-c", code], capture_output=True)
"""
STUCK_IN_PYTHON = """
    import time
    stage_watchdog.GRACE = 2
    with stages.stage("read the files", 1):
        time.sleep(120)
"""
# Windows takes seconds to name every window, and may never finish; the time limit does not wait for it.
STUCK_WHILE_LISTING = """
    import time
    stage_watchdog.platform.system = lambda: "Windows"
    stage_watchdog.subprocess.run = lambda *_args, **_kwargs: time.sleep(120)
""" + STUCK_IN_PYTHON.replace("GRACE = 2", "GRACE = 10")


def run(root: Path, body: str) -> tuple[subprocess.CompletedProcess, float]:
    script = root / "check.py"
    script.write_text(textwrap.dedent(f"""
        import json, sys
        from pathlib import Path
        sys.path.insert(0, {str(CI)!r})
        import stage_watchdog
        report = Path({str(root / 'results.json')!r})
        stages = stage_watchdog.Stages(
            report, total=60, failed=lambda stage: report.write_text(json.dumps({{"failed_stage": stage}})))
        """) + textwrap.dedent(body) + "\nstages.close()\nprint('finished')\n", encoding="utf-8")
    began = time.monotonic()
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=90, check=False)
    return done, time.monotonic() - began


class StageWatchdogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def evidence(self) -> tuple[str, str, dict]:
        return ((self.root / "results.progress.log").read_text("utf-8"),
                (self.root / "results.processes.log").read_text("utf-8"),
                json.loads((self.root / "results.json").read_text("utf-8")))

    @unittest.skipIf(psutil is None, "psutil is not installed; it lists and stops the processes")
    def test_a_grandchild_holding_the_output_cannot_hang_the_check(self):
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.kill)
        done, seconds = run(self.root, STUCK_CHILD)
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("finished", done.stdout)
        self.assertLess(seconds, 45)
        progress, processes, report = self.evidence()
        self.assertIn("TIMED OUT cast a film", progress)
        self.assertEqual(report, {"failed_stage": "cast a film"})
        self.assertGreaterEqual(processes.count("time.sleep(120)"), 2, "listed while still running")
        self.assertIsNone(bystander.poll(), "a process this check did not start must survive")

    def test_a_check_stuck_in_python_is_ended_and_says_where(self):
        done, seconds = run(self.root, STUCK_IN_PYTHON)
        self.assertNotEqual(done.returncode, 0)
        self.assertLess(seconds, 60)
        progress, _processes, report = self.evidence()
        self.assertEqual(report, {"failed_stage": "read the files"})
        self.assertRegex(progress, r'File ".*check\.py", line \d+')

    def test_a_process_list_that_never_finishes_still_leaves_what_it_found(self):
        done, seconds = run(self.root, STUCK_WHILE_LISTING)
        self.assertNotEqual(done.returncode, 0)
        self.assertLess(seconds, 60)
        _progress, processes, report = self.evidence()
        self.assertEqual(report, {"failed_stage": "read the files"})
        self.assertTrue(processes.startswith("While running: read the files\n"))
        if psutil is not None:
            self.assertIn("check.py", processes, "the list made before the stall must be kept")

    def test_an_ordinary_failure_also_lists_the_processes(self):
        done, _seconds = run(self.root, '\nwith stages.stage("install", 30):\n    raise OSError("1618")\n')
        self.assertIn("OSError: 1618", done.stderr)
        progress, processes, report = self.evidence()
        self.assertIn("FAILED install", progress)
        self.assertTrue(processes.startswith("While running: install\n"))
        self.assertEqual(report, {"failed_stage": "install"})

    def test_a_good_run_records_each_stage_and_no_failure(self):
        done, _seconds = run(self.root, '\nwith stages.stage("install", 30):\n    pass\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("finished", done.stdout)
        self.assertIn("passed install", (self.root / "results.progress.log").read_text("utf-8"))
        self.assertFalse((self.root / "results.processes.log").exists())

    def test_a_stage_never_outlives_the_whole_check(self):
        stages = stage_watchdog.Stages(self.root / "results.json", total=5)
        self.addCleanup(stages.close)
        with patch.object(stage_watchdog.threading, "Timer") as timer, stages.stage("cast a film", 300):
            self.assertLessEqual(timer.call_args.args[0], 5)


if __name__ == "__main__":
    unittest.main()
