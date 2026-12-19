"""A SIGKILLed test process leaves no daemon behind, even as an unreaped zombie (#3768).

The sandbox watchdog used ``kill(parent, 0)``, which succeeds for a zombie, so a
pytest killed under a parent that never ``wait()``s kept its daemons alive for
as long as that parent lived (Refs #3729). Linux only: it reads /proc.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import headless_e2e as e2e  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not Path("/proc/self/stat").exists(), reason="reads Linux /proc")]

OWNER = '''
import subprocess, sys, time
sys.path.insert(0, {scripts!r})
import headless_e2e as e2e
box = e2e.Sandbox()
# A stand-in daemon: runs out of the sandbox HOME in its own session, as the real one does.
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                         cwd=box.root, env=box.env(), start_new_session=True)
print(box.root, child.pid, flush=True)
time.sleep(300)
'''


def _state(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return "-"


def _wait_until(predicate, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


@pytest.mark.parametrize("reap_owner", [False, True], ids=["zombie-owner", "reaped-owner"])
def test_killed_owner_leaves_no_daemon_or_sandbox(reap_owner):
    owner = subprocess.Popen([sys.executable, "-c", OWNER.format(scripts=str(ROOT / "scripts"))],
                             stdout=subprocess.PIPE, text=True)
    root, daemon = None, 0
    try:
        root_text, pid_text = owner.stdout.readline().split()
        root, daemon = Path(root_text), int(pid_text)
        assert _state(daemon) not in ("-", "Z")
        os.kill(owner.pid, signal.SIGKILL)
        if reap_owner:
            owner.wait(10)
        else:  # the parent never waits: the owner stays a zombie
            assert _wait_until(lambda: _state(owner.pid) == "Z", 5)
        assert _wait_until(lambda: _state(daemon) in ("-", "Z")), "daemon outlived its killed owner"
        assert _wait_until(lambda: not root.exists()), "sandbox outlived its killed owner"
    finally:
        if daemon and _state(daemon) not in ("-", "Z"):
            os.kill(daemon, signal.SIGKILL)
        owner.kill()
        owner.wait(10)
        if root is not None:
            e2e.reap(root)
