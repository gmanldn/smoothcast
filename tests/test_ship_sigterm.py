"""A terminated ship stops: no queued check starts and no child group survives (#9544)."""
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX signals and process groups")

SHIP = textwrap.dedent("""
    import sys
    sys.path.insert(0, sys.argv[1])
    import agent
    from ci import process_budget

    out = sys.argv[2]
    # Each "check" is a child group of its own, holding a grandchild too.
    CHILD = ("import os, subprocess, sys, time; "
             "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
             "open(sys.argv[1], 'w').write(f'{os.getpid()} {g.pid}'); time.sleep(60)")

    def check(cmd, budget):
        mark = out + "/" + cmd[-1].rsplit("/", 1)[-1] + ".pids"
        done = process_budget.run_bounded([sys.executable, "-c", CHILD, mark], timeout=60, slots=8)
        return None, done.status

    agent._run_once = check
    agent.pytest_workers = lambda files, *_: min(files, 2)  # not memory-dependent
    agent.exit_on_sigterm()
    files = [f"tests/test_fake_{n}.py" for n in range(int(sys.argv[3]))]
    agent.run_headless_check([sys.executable, "-m", "pytest", "-q", *files], 60)
""")


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        if os.path.isdir("/proc/self"):
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _wait_for(condition, seconds=20.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("files", [1, 8])  # a single invocation, and the per-file pool
def test_sigterm_ends_ship_and_every_child_group(tmp_path, files):
    env = {**os.environ, "SMOOTHCAST_PROCESS_BUDGET_DIR": str(tmp_path / "budget")}
    ship = subprocess.Popen([sys.executable, "-c", SHIP, str(SCRIPTS), str(tmp_path), str(files)], env=env)
    pids: list[int] = []

    def marks():
        return [p for p in tmp_path.glob("*.pids") if len(p.read_text().split()) == 2]

    try:
        assert _wait_for(lambda: len(marks()) == min(files, 2)), "checks did not start"
        ship.send_signal(signal.SIGTERM)
        assert ship.wait(timeout=20) == 128 + signal.SIGTERM
        started = marks()
        assert len(started) == min(files, 2), "a queued check started after the signal"
        pids = [int(x) for p in started for x in p.read_text().split()]
        assert _wait_for(lambda: not any(map(_alive, pids))), "a child group survived"
    finally:
        ship.kill()
        ship.wait(timeout=10)
        for p in marks():
            for pid in map(int, p.read_text().split()):
                if _alive(pid):
                    os.kill(pid, signal.SIGKILL)
