"""A hung test under xdist must leave a stack behind (#9075).

pytest-timeout's thread method writes its dump to the worker's redirected stdout and
calls ``os._exit``, so the controller only reports a crashed worker.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _ini_dump_after() -> int:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return int(re.search(r"^faulthandler_timeout = (\d+)$", text, re.MULTILINE).group(1))


def test_stacks_are_dumped_before_any_thread_timeout_kills_the_worker():
    limits = [int(limit)
              for workflow in (ROOT / ".github" / "workflows").glob("*.yml")
              for limit in re.findall(r"--timeout=(\d+) --timeout-method=thread",
                                      workflow.read_text(encoding="utf-8"))]
    assert limits
    assert 0 < _ini_dump_after() < min(limits)


def test_silent_worker_death_is_preceded_by_the_hung_stack(tmp_path):
    pytest.importorskip("xdist")
    pytest.importorskip("pytest_timeout")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_wedged.py").write_text(
        "import threading\n\n\ndef test_wedged():\n    threading.Event().wait(60)\n",
        encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    # A test HOME hides the user site directory; keep the parent's import path.
    env["PYTHONPATH"] = os.pathsep.join(entry for entry in sys.path if entry)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "1",
         "--max-worker-restart=0", "--timeout=6", "--timeout-method=thread",
         "-o", "faulthandler_timeout=2", "test_wedged.py"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90, check=False)
    assert run.returncode != 0
    assert "node down: Not properly terminated" in run.stdout
    assert "Timeout (0:00:02)!" in run.stderr
    assert "in test_wedged" in run.stderr
