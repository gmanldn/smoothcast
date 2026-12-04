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


def test_default_mode_is_still_gtk_until_cutover_flag_flips():
    assert daemon_default.selected([], {}) is (daemon_default.DEFAULT_MODE == "daemon")
    assert daemon_default.selected([], {"SMOOTHCAST_LAUNCH": "daemon"}) is True
    assert daemon_default.selected(["--web-daemon"], {}) is True
    assert daemon_default.selected([], {"SMOOTHCAST_LAUNCH": "native"}) is False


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
])
def test_canonical_sc_daemon_route_skips_native_activation_and_probe(monkeypatch, args, mode):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.delenv("SMOOTHCAST_UPDATE_APPLIED", raising=False)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH", mode)
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_wait_install_idle", lambda *a, **k: None)
    monkeypatch.setattr(launch, "ensure_single_instance", lambda *a, **k: pytest.fail("GTK activation"))
    monkeypatch.setattr(launch, "runtime_ready", lambda: pytest.fail("GTK dependency probe"))
    monkeypatch.setattr(sc, "_bootstrap", lambda *a, **k: pytest.fail("GTK bootstrap"))
    seen = []
    monkeypatch.setattr(launch, "main", lambda args, **kw: seen.append((args, kw)) or 7)
    assert sc.main(args) == 7
    assert seen == [(args[1:], {"prechecked": True})]


def test_canonical_sc_native_route_retains_single_instance_guard(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_entrypoint", ROOT / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH", "native")
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_wait_install_idle", lambda *a, **k: None)
    monkeypatch.setattr(launch, "ensure_single_instance", lambda *a, **k: 17)
    monkeypatch.setattr(launch, "main", lambda *a, **k: pytest.fail("native guard was bypassed"))
    assert sc.main(["--portable"]) == 17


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
