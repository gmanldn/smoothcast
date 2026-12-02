"""Headless profile loading shares the installed profile and validation policy."""
import json
from pathlib import Path
import subprocess
import sys
from unittest import mock

import config_persistence
import config_defaults


def test_default_profile_path_resolves_when_called(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for folder, quality in ((first, "high"), (second, "saver")):
        folder.mkdir()
        (folder / "config.json").write_text(
            json.dumps({"schema_version": 1, "quality": quality}), encoding="utf-8")
    with mock.patch("paths.config_dir", side_effect=[first, second]):
        assert config_persistence.load_config()["quality"] == "high"
        assert config_persistence.load_config()["quality"] == "saver"


def test_explicit_legacy_path_takes_precedence(tmp_path):
    profile = tmp_path / "legacy.json"
    profile.write_text(json.dumps({"schema_version": 1, "quality": "high"}),
                       encoding="utf-8")
    with mock.patch("paths.config_dir", side_effect=AssertionError("wrong profile")):
        assert config_persistence.load_config(profile)["quality"] == "high"


def test_missing_profile_has_independent_defaults(tmp_path):
    profile = tmp_path / "missing.json"
    first = config_persistence.load_config(profile)
    first["recents"].append("test.mp4")
    assert config_persistence.load_config(profile)["recents"] == []
    assert config_defaults.DEFAULTS["recents"] == []


def test_profile_load_does_not_import_gui_or_start_writer(tmp_path):
    src = Path(__file__).resolve().parents[1] / "src"
    code = """
import sys
from pathlib import Path

class RejectGUI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "gi" or fullname.startswith("gi.") or fullname == "cast_widgets":
            raise AssertionError("GUI dependency: " + fullname)
        return None

sys.meta_path.insert(0, RejectGUI())
import config_persistence
assert config_persistence.load_config(Path(sys.argv[1]))["device"] == ""
assert config_persistence._writer is None
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path / "missing.json")],
                   cwd=src, check=True, timeout=15)
