"""Packaging entries start the web-first service only when the launcher supports it (#2156)."""
from pathlib import Path
import importlib.util
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import web_first  # noqa: E402


def _load_installer():
    spec = importlib.util.spec_from_file_location("install_desktop_wf", ROOT / "scripts" / "install_desktop.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(tmp_path, launch_text):
    (tmp_path / "setup").mkdir()
    (tmp_path / "sc.py").write_text("")
    if launch_text is not None:
        (tmp_path / "setup" / "launch.py").write_text(launch_text)
    return tmp_path


def test_flag_contract_is_web():
    assert web_first.WEB_FLAG == "--web"


def test_probe_requires_launcher_flag(tmp_path):
    assert not web_first.launcher_supports_web(_tree(tmp_path, None))
    assert web_first.web_arguments(tmp_path) == []
    (tmp_path / "setup" / "launch.py").write_text('if args[:1] == ["--web"]:\n    pass\n')
    assert web_first.web_arguments(tmp_path) == ["--web"]


def test_desktop_entry_passes_web_flag_only_when_supported(tmp_path):
    installer = _load_installer()
    root = _tree(tmp_path, "nothing\n")
    assert b" --web " not in installer.desktop_entry(root / "sc.py")
    (root / "setup" / "launch.py").write_text('"--web"\n')
    entry = installer.desktop_entry(root / "sc.py").decode()
    # Desktop Entry quoting escapes backslashes (including native Windows
    # separators) and reserved characters independently of the host OS.
    path = str((root / "sc.py").resolve())
    escaped = path.translate(str.maketrans({"\\": "\\\\", '"': '\\"', "$": "\\$",
                                           chr(96): "\\" + chr(96), "%": "%%"}))
    assert f'Exec="{escaped}" --web %F\n' in entry


def test_batch_launcher_gates_web_flag_and_forwards_it():
    text = (ROOT / "SmoothCast.bat").read_text()
    assert "-Launch %SC_WEB% %*" in text
    assert 'set "SC_WEB=--web"' in text
