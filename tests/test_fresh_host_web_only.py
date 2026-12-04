"""A brand-new PC installs and boots SmoothCast with only the web UI: no GTK anywhere (#2007, #3106).

Two process-level proofs on an isolated HOME/XDG tree with ``gi`` unimportable (``sys.modules['gi'] = None``
in the driver and a ``PYTHONPATH`` shim whose ``gi.py`` records the importer, then raises ``ImportError``):

1. the install-side logic (bootstrap package sets, venv flags, the managed probe) never wants GTK;
2. ``sc.py --boot`` (the real launcher, no browser) serves the portal against a loopback fakecast
   receiver, leaks no PIN into logs, is attached to by a second boot, and stops cleanly on SIGTERM.

UNVERIFIED: Windows (MSYS2/MSI) and macOS (Homebrew) have no host here; only their pure package/env
selection is asserted. Linux only for the process tests. Never opens a window or leaves loopback.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from urllib.request import urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
import local_api_transport  # noqa: E402
from daemon_isolation import guarded  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux process test")]

MARKER = "gi-import-attempts.log"

# The shim records who tried to import gi, then raises: a swallowed ImportError still leaves a trace.
RECORDING_GI = textwrap.dedent('''
    import os, sys
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", {marker!r}), "a") as log:
        log.write("%d %s\\n" % (os.getpid(), " ".join(sys.argv)[:200]))
    raise ImportError("gi is blocked: the web-only host has no GTK")
''').format(marker=MARKER)

INSTALL_DRIVER = textwrap.dedent('''
    import os, sys, tempfile
    from pathlib import Path
    sys.modules["gi"] = None
    sys.path[:0] = [{setup!r}, {src!r}]
    import bootstrap, managed_probe

    assert not bootstrap.gtk_required()
    for manager, packages in bootstrap.LINUX_CORE_PACKAGES.items():
        assert bootstrap.linux_packages(manager) == packages, manager
        assert not any("gtk" in p or "gobject" in p or "-gi" in p or "adw" in p or "libadwaita" in p
                       for p in packages), (manager, packages)
    assert not any(p.startswith(("pygobject", "gtk4", "libadwaita")) for p in bootstrap.macos_packages())
    assert not any("gtk4" in p or "gobject" in p or "libadwaita" in p for p in bootstrap.windows_packages())
    env = bootstrap.windows_env(Path("/nonexistent-msys2"))
    assert "GI_TYPELIB_PATH" not in env and "PYGI_DLL_PATH" not in env, env
    assert bootstrap.venv_site_flags() == []
    # With gi unimportable the GTK probe is skipped, not failed.
    assert bootstrap.gui_ok(sys.executable) is True
    assert bootstrap.works(sys.executable, "import sys; sys.exit(0)")

    with tempfile.TemporaryDirectory() as temp:
        generation = Path(temp) / "gen"
        generation.mkdir()
        (generation / "src").symlink_to(Path({src!r}))
        assert managed_probe.entry_present(generation)
        # The probe must run the daemon payload without GI and without a GTK entry point.
        assert managed_probe.daemon_importable(generation, sys.executable) is True
        assert managed_probe.default_probe(generation, fallback_python=Path(sys.executable)) is True
        broken = Path(temp) / "gi-daemon"
        (broken / "src").mkdir(parents=True)
        (broken / "src" / "sc_core_daemon.py").write_text("import gi\\n")
        assert managed_probe.default_probe(broken, fallback_python=Path(sys.executable)) is False
    print("INSTALL-OK")
''').format(setup=str(ROOT / "setup"), src=str(ROOT / "src"))

# The same launcher driver as tests/test_daemon_launch_process.py, with gi poisoned in-process too.
BOOT_DRIVER = textwrap.dedent('''
    import os, runpy, sys
    from pathlib import Path

    sys.modules["gi"] = None
    sys.path[:0] = [{setup!r}, {src!r}]
    import browser_open
    import launch

    def no_browser(*_a, **_k):
        raise AssertionError("--boot must not open a browser")

    browser_open.make_opener = no_browser
    launch.VENV = Path(os.environ["HOME"]) / "missing-venv"

    def no_desktop(*args, **kwargs):
        raise AssertionError("sc.py attempted native GTK startup")

    launch.ensure_single_instance = no_desktop
    launch.runtime_ready = no_desktop
    os.environ.pop("SMOOTHCAST_TEST_CONTEXT")  # outer launcher only; the daemon keeps it below
    runtime_environment = launch.runtime_environment
    launch.runtime_environment = lambda: dict(runtime_environment(), SMOOTHCAST_TEST_CONTEXT="1")
    sys.argv[1:1] = ["--portable"]
    runpy.run_path({launcher!r}, run_name="__main__")
''').format(setup=str(ROOT / "setup"), src=str(ROOT / "src"), launcher=str(ROOT / "sc.py"))


@pytest.fixture
def host():
    """A clean isolated host: empty HOME/XDG, recording gi blocker, loopback fakecast."""
    box = guarded(e2e.Sandbox(), tolerate=("src/link_sandbox_probe.py",))
    (box.block / "gi.py").write_text(RECORDING_GI, encoding="utf-8")
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    try:
        yield box, receiver
    finally:
        box.reap_strays()
        receiver.stop()
        box.close()


def gi_attempts(box) -> list[str]:
    path = box.root / MARKER
    return path.read_text().splitlines() if path.exists() else []


def host_env(box, receiver) -> dict[str, str]:
    return {**box.service_env(receiver.port), "SMOOTHCAST_PORTABLE_LATEST": "0"}


def boot_once(box, receiver, timeout: float = 90.0) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", BOOT_DRIVER, "--boot"], cwd=box.root,
                          env=host_env(box, receiver), capture_output=True, text=True, timeout=timeout)


def endpoint(box) -> dict:
    return json.loads(box.socket_path.with_name("core.json").read_text())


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


def wait_gone(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:  # a zombie child of this test run still answers kill(0)
            if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                return True
        except OSError:
            return True
        time.sleep(0.1)
    return False


def test_the_gi_shim_is_a_real_blocker_and_records_importers(host):
    box, _receiver = host
    for code in ("import gi", "import gi.repository"):
        result = subprocess.run([sys.executable, "-c", code], env=box.env(),
                                capture_output=True, text=True, timeout=10)
        assert result.returncode != 0 and "gi is blocked" in result.stderr
    assert len(gi_attempts(box)) == 2  # the positive control: an import attempt leaves a trace


def test_install_logic_never_wants_gtk_on_a_fresh_host(host):
    box, receiver = host
    result = subprocess.run([sys.executable, "-c", INSTALL_DRIVER], cwd=box.root,
                            env=host_env(box, receiver), capture_output=True, text=True, timeout=180)
    assert result.returncode == 0 and "INSTALL-OK" in result.stdout, result.stderr[-2500:]
    assert gi_attempts(box) == [], "install-side code reached for gi"


def test_boot_serves_attaches_and_stops_cleanly_without_gi(host):
    box, receiver = host
    cfg = box.root / "config" / "cast-control" / "config.json"
    cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "house_pin_enabled": True}))

    first = boot_once(box, receiver)
    assert first.returncode == 0, first.stderr[-2500:]
    info = endpoint(box)
    pid, url = info["pid"], info["url"]
    try:
        # portal URL reachable and the status JSON is served
        with urlopen(url, timeout=5) as page:
            assert page.status == 200 and b"SmoothCast" in page.read()
        port = box.portal_port
        client = e2e.PortalClient(port)
        client.login()
        state = client.state()
        assert isinstance(state, dict) and state

        # the local API answers, and the daemon holds a receiver owner for the loopback fakecast
        # (an unattached daemon refuses with "no_receiver_owner"; see test_headless_e2e_fakecast)
        status = local_api_transport.request(box.socket_path, "status", {})
        assert status["ok"] is True and status["result"]["room"]["playback"]["status"] == "idle"
        refused = local_api_transport.request(box.socket_path, "pause", {})
        assert refused["result"].get("reason") != "no_receiver_owner", refused

        # --boot is quiet: the URL is printed, the PIN is not, and no browser was asked for
        assert url in first.stderr
        for text in (first.stdout, first.stderr):
            assert e2e.PIN not in text
        log = (box.socket_path.with_name("core.log")
               if box.socket_path.with_name("core.log").exists()
               else next(box.root.glob("state/**/core.log"), None))
        assert log is not None and e2e.PIN not in log.read_text("utf-8", "replace")
        assert info.get("pin") == e2e.PIN  # the private endpoint file holds it, by design

        # no process imported gi: the shim logged nothing, the daemon has the shim first and no GI libs
        assert gi_attempts(box) == []
        environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        assert f"PYTHONPATH={box.block}".encode() in environ
        maps = Path(f"/proc/{pid}/maps").read_text(errors="replace")
        assert "_gi" not in maps and "girepository" not in maps and "libgtk" not in maps

        # a second boot attaches to the running owner instead of starting another
        second = boot_once(box, receiver)
        assert second.returncode == 0, second.stderr[-2500:]
        assert endpoint(box)["pid"] == pid
        assert daemon_pids(box) == [pid]
        assert e2e.PIN not in second.stdout + second.stderr

        # SIGTERM stops it cleanly: process gone, endpoint and socket removed, no traceback
        os.kill(pid, signal.SIGTERM)
        assert wait_gone(pid, 25.0), "daemon ignored SIGTERM"
        assert not box.socket_path.with_name("core.json").exists()
        assert not box.socket_path.exists()
        assert "Traceback" not in log.read_text("utf-8", "replace")
        assert gi_attempts(box) == []
    finally:
        box.reap_strays()


def test_package_check_proves_the_daemon_payload_not_gtk(host):
    """``--_smoothcast-package-check`` (frozen only) now imports the web daemon and refuses gi."""
    box, _receiver = host
    code = textwrap.dedent('''
        import sys
        sys.modules["gi"] = None
        sys.path.insert(0, {src!r})
        import cli, frozen_runtime
        frozen_runtime.is_frozen = lambda: True
        sys.argv = ["SmoothCast", "--_smoothcast-package-check"]
        raise SystemExit(cli.main())
    ''').format(src=str(ROOT / "src"))
    result = subprocess.run([sys.executable, "-c", code], cwd=box.root, env=box.env(),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-1500:]
    assert len(result.stdout.strip()) == 64 and gi_attempts(box) == []


def test_desktop_entry_for_a_daemon_launcher_has_no_window_wait_or_wm_class(tmp_path):
    import install_desktop
    for mode, notify in (("daemon", "false"), ("native", "true")):
        tree = tmp_path / mode
        (tree / "setup").mkdir(parents=True)
        (tree / "setup" / "daemon_default.py").write_text(f'DEFAULT_MODE = "{mode}"\n')
        (tree / "sc.py").write_text("# launcher\n")
        entry = install_desktop.desktop_entry(tree / "sc.py").decode()
        assert f"StartupNotify={notify}\n" in entry
        assert ("StartupWMClass=" in entry) is (notify == "true")


def test_managed_release_with_only_the_web_daemon_counts_as_launchable(tmp_path):
    import managed_probe
    release = tmp_path / "release"
    (release / "src").mkdir(parents=True)
    assert not managed_probe.entry_present(release)
    (release / managed_probe.DAEMON_ENTRY).write_text("# daemon\n")
    assert managed_probe.entry_present(release)
