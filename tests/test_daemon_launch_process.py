"""Process-level launch of the headless daemon through the real launcher (#2007 cutover prep).

A child process runs ``sc.py --portable --web-daemon`` with isolated HOME/XDG,
no display or desktop runtime, ``gi`` blocked and a recording browser opener.
The daemon is the real ``src/sc_core_daemon.py``. Linux only.
"""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from urllib.request import urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import headless_e2e as e2e  # noqa: E402
from daemon_isolation import guarded  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux process test")]

DRIVER = textwrap.dedent('''
    import os, runpy, sys
    from pathlib import Path

    sys.path[:0] = [{setup!r}, {src!r}]
    import browser_open
    import launch

    browser_open.make_opener = lambda **_k: (lambda url: print("OPENED " + url, flush=True) or True)
    launch.VENV = Path(os.environ["HOME"]) / "missing-venv"

    def no_desktop(*args, **kwargs):
        raise AssertionError("sc.py attempted native GTK startup")

    launch.ensure_single_instance = no_desktop
    launch.runtime_ready = no_desktop
    # Clear the launcher guard only for the outer command. The daemon still
    # needs the sandbox flag to skip real receiver discovery.
    os.environ.pop("SMOOTHCAST_TEST_CONTEXT")
    runtime_environment = launch.runtime_environment
    launch.runtime_environment = lambda: dict(runtime_environment(), SMOOTHCAST_TEST_CONTEXT="1")
    sys.argv[1:1] = ["--portable"]
    runpy.run_path({launcher!r}, run_name="__main__")
''').format(setup=str(ROOT / "setup"), src=str(ROOT / "src"), launcher=str(ROOT / "sc.py"))


@pytest.fixture
def sandbox():
    # The launcher's link-sandbox self-test (#588) opens a LAN listener; refused here, by design.
    box = guarded(e2e.Sandbox(), tolerate=("src/link_sandbox_probe.py",))
    yield box
    box.close()


def launch_once(box, *, bind: str = "127.0.0.1", port: int | None = None, args=("--web-daemon",), timeout=90):
    env = {**box.env(), "SMOOTHCAST_PORTABLE_LATEST": "0", "SMOOTHCAST_PORTAL_BIND": bind,
           "SMOOTHCAST_PORTAL_PORT": str(port or box.portal_port), "SMOOTHCAST_PIN": e2e.PIN}
    return subprocess.run([sys.executable, "-c", DRIVER, *args], cwd=box.root, env=env,
                          capture_output=True, text=True, timeout=timeout)


def endpoint(box) -> dict:
    return json.loads((box.socket_path.with_name("core.json")).read_text())


def daemon_pids(box) -> list[int]:
    marker = str(box.root).encode()
    found = []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            argv = (entry / "cmdline").read_bytes()
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if b"sc_core_daemon.py" in argv and marker in environ:
            found.append(int(entry.name))
    return found


def enable_house_pin(box) -> None:
    """Turn the House PIN on in the sandbox profile, as the owner would in Preferences."""
    cfg = box.root / "config" / "cast-control" / "config.json"
    cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "house_pin_enabled": True}))


def test_launch_prints_url_opens_browser_and_second_launch_attaches(sandbox):
    # The launcher prints the room PIN only when the profile requires one (off by default).
    enable_house_pin(sandbox)
    first = launch_once(sandbox)
    assert first.returncode == 0, first.stderr[-1500:]
    url = endpoint(sandbox)["url"]
    assert f"OPENED {url}" in first.stdout
    assert "room PIN" in first.stderr
    pid = endpoint(sandbox)["pid"]
    try:
        with urlopen(url, timeout=5) as page:
            assert page.status == 200
            assert b"SmoothCast" in page.read()
        second = launch_once(sandbox)
        assert second.returncode == 0, second.stderr[-1500:]
        # Attached to the running daemon: #3841 raises at most one tab, so the
        # second launch reports the same URL on stderr and opens no new tab.
        assert "OPENED" not in second.stdout and url in second.stderr
        assert endpoint(sandbox)["pid"] == pid             # no second daemon replaced the first
        assert pid in daemon_pids(sandbox)
        assert len(daemon_pids(sandbox)) == 1
        quiet = launch_once(sandbox, args=("--web-daemon", "--minimised"))
        assert quiet.returncode == 0 and "OPENED" not in quiet.stdout  # updater restart: no browser
        assert url in quiet.stderr
    finally:
        sandbox.reap_strays()


def test_launch_failure_prints_the_log_path_and_is_non_zero(sandbox):
    # An address this host does not own cannot be bound: the daemon exits 1 before serving.
    env_bind = "203.0.113.77"
    result = launch_once(sandbox, bind=env_bind)
    sandbox.reap_strays()
    assert result.returncode != 0
    assert "core.log" in result.stderr
    assert "OPENED" not in result.stdout
