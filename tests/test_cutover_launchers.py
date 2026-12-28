"""Every packaging entry (desktop entry, Start Menu via SmoothCast.bat, macOS app) is web-first (#2007)."""
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT / "scripts"))
import launch  # noqa: E402
import shortcuts  # noqa: E402
import web_first  # noqa: E402


def test_repo_launcher_advertises_web_flag_so_entries_pass_it():
    assert web_first.launcher_supports_web(ROOT)
    assert web_first.web_arguments(ROOT) == ["--web"]


def test_windows_batch_launcher_sees_the_flag():
    bat = (ROOT / "SmoothCast.bat").read_text()
    assert 'SC_WEB=--web' in bat
    # launch.py accepting the flag is behaviour: web_first's probe of this tree says so.
    assert web_first.web_arguments(ROOT) == ["--web"]


def test_macos_app_launcher_passes_web_flag():
    # The launcher targets macOS even when this test runs on Windows.
    python, launcher = PurePosixPath("/py"), PurePosixPath("/r/sc.py")
    script = shortcuts.app_launcher(python, launcher, web=["--web"])
    assert script.endswith('/r/sc.py --web "$@"\n')
    assert "--web" not in shortcuts.app_launcher(python, launcher)


def test_web_flag_is_stripped_before_daemon_start(monkeypatch):
    seen = {}
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH", "daemon")
    monkeypatch.setattr(launch.daemon_default, "run", lambda args, **k: seen.setdefault("a", args) and 0)
    launch.main(["--web", "--web-daemon"])
    assert seen["a"] == []
