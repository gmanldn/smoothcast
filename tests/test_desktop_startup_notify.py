"""StartupNotify follows the launch mode so the flip needs no packaging edit (#2007)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import install_desktop as desktop  # noqa: E402


def _tree(tmp_path, mode_line):
    (tmp_path / "setup").mkdir()
    (tmp_path / "sc.py").touch()
    if mode_line is not None:
        (tmp_path / "setup" / "daemon_default.py").write_text(mode_line + "\n")
    return tmp_path / "sc.py"


def test_native_default_keeps_startup_notify(tmp_path):
    assert b"StartupNotify=true\n" in desktop.desktop_entry(_tree(tmp_path, 'DEFAULT_MODE = "native"'))


def test_daemon_default_turns_it_off(tmp_path):
    assert b"StartupNotify=false\n" in desktop.desktop_entry(_tree(tmp_path, 'DEFAULT_MODE = "daemon"'))


def test_unreadable_mode_fails_to_the_current_behaviour(tmp_path):
    assert b"StartupNotify=true\n" in desktop.desktop_entry(_tree(tmp_path, None))


def _repository_mode() -> str:
    import importlib.util
    spec = importlib.util.spec_from_file_location("daemon_default_under_test", ROOT / "setup" / "daemon_default.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DEFAULT_MODE


def test_repository_default_matches_its_entry():
    expected = "false" if _repository_mode() == "daemon" else "true"
    assert f"StartupNotify={expected}\n".encode() in desktop.desktop_entry(ROOT / "sc.py")
