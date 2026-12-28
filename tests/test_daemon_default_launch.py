"""Cutover launch plumbing (#2007 slice 9): daemon launch + browser opener, GTK-free."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT / "src"))
import browser_open  # noqa: E402
import daemon_default  # noqa: E402
import launch  # noqa: E402


def test_daemon_is_the_only_launch_after_the_cutover():
    # #2007 owner ruling: no --gtk opt-in and no native fallback; legacy opt-outs are ignored.
    assert daemon_default.DEFAULT_MODE == "daemon"
    assert daemon_default.selected([], {}) is True
    assert daemon_default.selected([], {"SMOOTHCAST_LAUNCH": "daemon"}) is True
    assert daemon_default.selected(["--web-daemon"], {}) is True
    assert daemon_default.selected([], {"SMOOTHCAST_LAUNCH": "native"}) is True


def test_run_starts_supervised_daemon_and_announces(tmp_path):
    seen = {}

    def fake_start(command, **kw):
        seen["command"] = command
        seen["kw"] = kw
        return 0

    code = daemon_default.run([], python="/py", root=tmp_path, env={"A": "1"},
                              running=lambda: False, start=fake_start, attach=lambda **k: 99)
    assert code == 0
    assert seen["command"] == ["/py", str(tmp_path / "src" / "sc_core_daemon.py")]
    assert seen["kw"]["cwd"] == tmp_path
    assert callable(seen["kw"]["opener"])


def test_run_attaches_when_daemon_already_running(tmp_path):
    code = daemon_default.run([], python="/py", root=tmp_path, env={},
                              running=lambda: True,
                              start=lambda *a, **k: pytest.fail("must not start a second daemon"),
                              attach=lambda **k: 0)
    assert code == 0


def test_no_browser_prints_open_this_url(capsys):
    opener = browser_open.make_opener(which=lambda n: None, platform="linux",
                                      env={}, popen=lambda *a, **k: pytest.fail("no spawn"),
                                      web_open=lambda url: False)
    assert opener("http://127.0.0.1:1/") is False
    assert "Open this URL in a browser: http://127.0.0.1:1/" in capsys.readouterr().err


def test_default_browser_used_when_not_app_mode():
    opened = []
    opener = browser_open.make_opener(which=lambda n: "/usr/bin/chromium", platform="linux",
                                      env={}, popen=lambda *a, **k: pytest.fail("app mode is opt-in"),
                                      web_open=lambda url: opened.append(url) or True)
    assert opener("http://h/") is True
    assert opened == ["http://h/"]


def test_app_mode_window_when_requested_and_available():
    spawned = []
    opener = browser_open.make_opener(
        which=lambda n: "/usr/bin/chromium" if n == "chromium" else None, platform="linux",
        env={"SMOOTHCAST_APP_WINDOW": "1"},
        popen=lambda cmd, **k: spawned.append(cmd), web_open=lambda url: pytest.fail("no tab"))
    assert opener("http://h/") is True
    assert spawned == [["/usr/bin/chromium", "--app=http://h/"]]


def test_app_mode_falls_back_to_default_browser_on_spawn_failure():
    def boom(*a, **k):
        raise OSError("nope")
    opened = []
    opener = browser_open.make_opener(which=lambda n: "/x/" + n, platform="linux",
                                      env={"SMOOTHCAST_APP_WINDOW": "1"}, popen=boom,
                                      web_open=lambda url: opened.append(url) or True)
    assert opener("http://h/") is True and opened


def test_only_http_urls_are_opened(capsys):
    opener = browser_open.make_opener(which=lambda n: None, platform="linux", env={},
                                      popen=None, web_open=lambda u: pytest.fail("bad url"))
    assert opener("file:///etc/passwd") is False


def test_launch_main_routes_to_daemon_when_selected(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH", "daemon")
    monkeypatch.setattr(launch.daemon_default, "run", lambda args, **k: 7)
    monkeypatch.setattr(launch, "ensure_single_instance",
                        lambda *a, **k: pytest.fail("daemon launch must not start GTK"))
    assert launch.main([]) == 7


def test_modules_never_import_gi():
    for path in (ROOT / "setup" / "daemon_default.py", ROOT / "src" / "browser_open.py"):
        text = path.read_text()
        assert "import gi" not in text and "gi_lazy" not in text


@pytest.mark.parametrize("args,mode", [
    (["--portable", "--web-daemon"], "native"),
    (["--portable"], "daemon"),
    (["--portable", "--boot"], "native"),
    (["--portable", "--boot", "--foreground"], "native"),
])
def test_every_sc_route_starts_the_daemon_without_gtk(monkeypatch, args, mode):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.delenv("SMOOTHCAST_UPDATE_APPLIED", raising=False)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH", mode)
    monkeypatch.setenv("SMOOTHCAST_PORTABLE_LATEST", "0")
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_wait_install_idle", lambda *a, **k: None)
    # The daemon owns its singleton: sc.py never probes for, or activates, a native window.
    probed = []
    monkeypatch.setattr(launch, "ensure_single_instance",
                        lambda *a, **k: probed.append(a[0]) or None)
    monkeypatch.setattr(launch, "runtime_ready", lambda: True)
    monkeypatch.setattr(sc, "_bootstrap", lambda *a, **k: pytest.fail("bootstrap must not run when ready"))
    seen = []
    monkeypatch.setattr(launch, "main", lambda args, **kw: seen.append((args, kw)) or 7)
    assert sc.main(args) == 7
    assert probed == []
    expected = args[1:] or ["--web-daemon"]
    assert seen == [(expected, {"prechecked": True})]


@pytest.mark.parametrize("already_running", [False, True])
def test_boot_never_constructs_browser_opener(monkeypatch, tmp_path, already_running):
    seen = []
    monkeypatch.setattr(browser_open, "make_opener",
                        lambda: pytest.fail("boot must not construct a browser opener"))
    assert daemon_default.selected(["--boot"], {"SMOOTHCAST_LAUNCH": "native"})
    def record(kind, **kw):
        seen.append((kind, kw["quiet"], kw["opener"]))
        return 0
    assert daemon_default.run(["--boot"], root=tmp_path, env={},
                              running=lambda: already_running,
                              start=lambda command, **kw: record("start", **kw),
                              attach=lambda **kw: record("attach", **kw)) == 0
    assert seen == [("attach" if already_running else "start", True, None)]


def test_boot_refuses_older_installed_launcher(monkeypatch, tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    (tmp_path / "sc.py").write_text("raise AssertionError('must not execute')\n")
    monkeypatch.setattr(sc.subprocess, "call", lambda *a, **k: pytest.fail("old launcher"))
    assert sc._launch_installed(tmp_path, ["--boot"]) == 1
    (tmp_path / "setup").mkdir()
    (tmp_path / "setup" / "daemon_default.py").write_text('BOOT_FLAG = "--boot"\n')
    assert sc._supports_boot(tmp_path)
    assert not sc._supports_boot(tmp_path, ["--boot", "--foreground"])
    (tmp_path / "setup" / "daemon_default.py").write_text(
        'BOOT_FLAG = "--boot"\nFOREGROUND_FLAG = "--foreground"\n')
    assert sc._supports_boot(tmp_path, ["--boot", "--foreground"])


@pytest.mark.parametrize("args", [["--boot", "--foreground", "--foreground"],
                                  ["--foreground", "--portable"], ["--boot", "--demo"]])
def test_sc_rejects_boot_flag_combinations_beyond_portable_and_foreground(args, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    if "--boot" in args:
        assert sc.main(args) == 2
        assert "--boot must be used alone" in capsys.readouterr().err



def test_boot_child_preserves_headless_mode_for_update_helpers(monkeypatch, tmp_path):
    seen = {}
    supplied = {"SMOOTHCAST_LAUNCH": "native"}
    monkeypatch.setattr(browser_open, "make_opener",
                        lambda: pytest.fail("boot must not construct browser opener"))

    def start(command, **kw):
        seen.update(kw)
        return 0

    assert daemon_default.run(["--boot"], root=tmp_path, env=supplied,
                              running=lambda: False, start=start) == 0
    assert seen["env"]["SMOOTHCAST_LAUNCH"] == "daemon"
    assert seen["env"]["SMOOTHCAST_NO_BROWSER"] == "1"
    assert supplied == {"SMOOTHCAST_LAUNCH": "native"}


def test_daemon_command_uses_matching_generation_root(tmp_path, monkeypatch):
    generation = tmp_path / "releases" / ("a" * 40)
    python = generation / ".venv/bin/python"
    calls = []
    monkeypatch.setattr(browser_open, "make_opener", lambda: pytest.fail("quiet boot"))
    assert daemon_default.run(["--boot"], python=python, root=tmp_path,
                              app_root=generation, env={}, running=lambda: False,
                              start=lambda command, **kw: calls.append((command, kw)) or 0) == 0
    assert calls[0][0] == [str(python), str(generation / "src/sc_core_daemon.py")]
    assert calls[0][1]["cwd"] == generation


def test_launcher_routes_to_verified_generation_not_flat_root(tmp_path, monkeypatch):
    generation = tmp_path / "releases" / ("a" * 40)
    python = generation / ".venv/bin/python"
    ms = launch.managed_startup
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(ms, "activated", lambda _: True)
    monkeypatch.setattr(ms, "settle", lambda _: "acked")
    monkeypatch.setattr(ms, "pending", lambda _: None)
    def select(root, *, entry):
        assert root == tmp_path and entry == ms.managed_probe.DAEMON_ENTRY
        return python, generation / "src/sc_core_daemon.py"
    monkeypatch.setattr(ms, "active_launch", select)
    monkeypatch.setattr(launch, "runtime_environment", lambda: {"PYTHONPATH": "old"})
    monkeypatch.setattr(launch, "runtime_python", lambda: pytest.fail("flat runtime"))
    calls = []
    monkeypatch.setattr(daemon_default, "run", lambda args, **kw: calls.append(kw) or 0)
    assert launch.launch_daemon(["--boot"]) == 0
    assert calls[0]["python"] == python and calls[0]["app_root"] == generation
    assert "PYTHONPATH" not in calls[0]["env"]
    monkeypatch.setattr(ms, "pending", lambda _: ("txn", "b" * 40))
    with pytest.raises(RuntimeError, match="no verified matching daemon"):
        launch.launch_daemon(["--boot"])


@pytest.mark.parametrize("alive,ack,expected", [(True, True, 0), (True, False, 1), (False, False, 1)])
def test_managed_daemon_requires_own_exact_receipt(tmp_path, monkeypatch, alive, ack, expected):
    import daemon_launch

    class Child:
        stopped = False
        def poll(self):
            return None if alive and not self.stopped else 3
        def terminate(self):
            self.stopped = True
        def wait(self, timeout):
            return 0

    child = Child()
    ms = launch.managed_startup
    commit = "a" * 40
    adopted, observed = [], []
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(ms, "adopt_pending", lambda *args: adopted.append(args))
    def start(command, *, cwd, env, opener, quiet, on_started):
        on_started(child)
        Path(env[ms.READY_ENV]).write_text(commit if ack else "b" * 40)
        return 0
    def await_ack(root, txn, sha, ready):
        observed.append((root, txn, sha))
        return ready.read_text() == sha
    monkeypatch.setattr(daemon_launch, "start", start)
    monkeypatch.setattr(ms, "await_acknowledgement", await_ack)
    assert launch.start_managed_daemon(["fake"], cwd=tmp_path, env={}, opener=None,
                                       quiet=True, pending=("txn", commit)) == expected
    assert adopted == [(tmp_path, "txn", commit)]
    assert observed == ([(tmp_path, "txn", commit)] if alive else [])
    assert child.stopped is (alive and not ack)


@pytest.mark.parametrize("args,expected", [
    (["--portable"], ["--web-daemon"]),
    (["--portable", "--minimised"], ["--web-daemon", "--minimised"]),
])
def test_ordinary_sc_launch_is_web_first(monkeypatch, args, expected):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    for key in ("SMOOTHCAST_TEST_CONTEXT", "SMOOTHCAST_LAUNCH", "SMOOTHCAST_UPDATE_APPLIED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SMOOTHCAST_PORTABLE_LATEST", "0")
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_wait_install_idle", lambda *a, **kw: None)
    monkeypatch.setattr(launch, "ensure_single_instance", lambda *a, **kw: pytest.fail("GTK activation"))
    monkeypatch.setattr(launch, "runtime_ready", lambda: pytest.fail("GTK probe"))
    monkeypatch.setattr(launch, "main", lambda args, **kw: 7 if args == expected else 99)
    assert sc.main(args) == 7


def test_web_intent_never_hands_off_to_a_pre_daemon_install(monkeypatch, tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    (tmp_path / "sc.py").touch()
    monkeypatch.setattr(sc.subprocess, "call", lambda *a, **kw: pytest.fail("old GTK launcher"))
    assert sc._launch_installed(tmp_path, ["--web-daemon"]) == 1
    (tmp_path / "setup").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "setup/daemon_default.py").write_text('FLAG = "--web-daemon"\n')
    assert not sc._supports_web(tmp_path)
    (tmp_path / "src/sc_core_daemon.py").touch()
    assert sc._supports_web(tmp_path)


def test_plain_sc_refreshes_registered_install_then_carries_web_intent(monkeypatch, tmp_path):
    import importlib.util
    import explicit_launch

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    for key in ("SMOOTHCAST_TEST_CONTEXT", "SMOOTHCAST_LAUNCH",
                "SMOOTHCAST_HANDOFF", "SMOOTHCAST_UPDATE_APPLIED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_wait_install_idle", lambda *a, **kw: None)
    monkeypatch.setattr(sc, "_installed_root", lambda *a, **kw: tmp_path)
    calls = []
    monkeypatch.setattr(explicit_launch, "refresh",
                        lambda root, target, source: calls.append(("refresh", root, target)) or 0)
    monkeypatch.setattr(sc, "_launch_installed",
                        lambda root, args, **kw: calls.append(("handoff", root, args, kw)) or 7)
    monkeypatch.setattr(launch, "main", lambda *a, **kw: pytest.fail("checkout launched"))
    assert sc.main([]) == 7
    assert calls == [("refresh", tmp_path, "linux"),
                     ("handoff", tmp_path, ["--web-daemon"], {"updated": True})]


@pytest.mark.parametrize("case,expected", [
    ("spawn_failed", True), ("child_failed", True), ("bad_receipt", True),
    ("live_child", False), ("other_owner", False), ("singleton", False),
    ("foreign_lease", False), ("good_receipt", False),
])
def test_failed_managed_daemon_rolls_back_only_after_own_child_exits(
        tmp_path, monkeypatch, case, expected):
    import daemon_launch

    class Child:
        stopped = False

        def poll(self):
            if case == "singleton":
                return daemon_launch.ALREADY_RUNNING
            if case == "child_failed" or self.stopped:
                return 1
            return None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout):
            return 0

    child = Child()
    ms = launch.managed_startup
    commit = "a" * 40
    calls = []
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(ms, "adopt_pending", lambda *a: case != "foreign_lease")
    monkeypatch.setattr(ms, "rollback_adopted", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(ms, "await_acknowledgement", lambda *a: case == "good_receipt")
    monkeypatch.setattr(daemon_launch, "core_running", lambda: case == "other_owner")

    def start(command, **kw):
        if case == "spawn_failed":
            return 1
        kw["on_started"](child)
        if case in ("child_failed", "live_child", "foreign_lease", "other_owner"):
            if case in ("foreign_lease", "other_owner"):
                child.stopped = True
            return 1
        return 0

    monkeypatch.setattr(daemon_launch, "start", start)
    result = launch.start_managed_daemon(["fake"], cwd=tmp_path, env={}, opener=None,
                                         quiet=True, pending=("txn", commit))
    assert result == (0 if case == "good_receipt" else 1)
    assert calls == ([(tmp_path, "txn", commit)] if expected else [])


@pytest.mark.parametrize("case", ["spawn_failed", "child_failed", "bad_receipt", "live_child",
                                  "other_owner", "singleton", "lost_race_result", "foreign_lease",
                                  "good_receipt"])
def test_rollback_only_follows_our_own_confirmed_exited_child(tmp_path, monkeypatch, case):
    """No outcome may signal anything but the spawned child, nor roll back while it lives."""
    import os

    import daemon_launch

    events = []

    class Child:
        exited = False

        def poll(self):
            if case in ("singleton", "lost_race_result"):
                return daemon_launch.ALREADY_RUNNING
            return 1 if self.exited or case == "child_failed" else None

        def terminate(self):
            events.append("terminate")
            self.exited = True

        def kill(self):
            events.append("kill")
            self.exited = True

        def wait(self, timeout):
            return 0

    child = Child()
    ms = launch.managed_startup
    rolled = []

    def rollback(*args):
        assert case == "spawn_failed" or child.poll() is not None, "rolled back while our child lived"
        rolled.append(args)
        return True

    def forbidden(*_a, **_k):
        raise AssertionError("signalled a process that is not our spawned child")

    for name in ("kill", "killpg"):
        monkeypatch.setattr(os, name, forbidden, raising=False)
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(ms, "adopt_pending", lambda *a: case != "foreign_lease")
    monkeypatch.setattr(ms, "rollback_adopted", rollback)
    monkeypatch.setattr(ms, "await_acknowledgement", lambda *a: case == "good_receipt")
    monkeypatch.setattr(daemon_launch, "core_running", lambda: case == "other_owner")

    def start(command, **kw):
        if case == "spawn_failed":
            return 1
        kw["on_started"](child)
        if case in ("foreign_lease", "other_owner"):
            child.exited = True
        if case == "lost_race_result":
            return daemon_launch.ALREADY_RUNNING
        return 1 if case in ("child_failed", "live_child", "foreign_lease", "other_owner") else 0

    monkeypatch.setattr(daemon_launch, "start", start)
    launch.start_managed_daemon(["fake"], cwd=tmp_path, env={}, opener=None,
                                quiet=True, pending=("txn", "a" * 40))
    assert all(event in ("terminate", "kill") for event in events)
    assert len(events) <= 1
    # Only a failure of our own, confirmed-exited child may reach the rollback.
    assert bool(rolled) is (case in ("spawn_failed", "child_failed", "bad_receipt"))
