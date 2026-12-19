"""Configuration is available without GTK, even in a clean core process."""
from pathlib import Path
import subprocess
import sys

import castctl
import config_control
import config_defaults


def test_defaults_import_without_gtk():
    src = Path(__file__).resolve().parents[1] / "src"
    code = """
import sys

class RejectGUI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "gi" or fullname.startswith("gi.") or fullname == "cast_widgets":
            raise AssertionError("GUI dependency: " + fullname)
        return None

sys.meta_path.insert(0, RejectGUI())
from config_defaults import DEFAULTS
assert DEFAULTS["schema_version"] == 1
assert DEFAULTS["device"] == ""
assert "cast_widgets" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], cwd=src, check=True, timeout=15)


def test_defaults_match_core_contract_and_are_not_mutated():
    defaults = config_defaults.DEFAULTS
    assert defaults["device"] == castctl.DEFAULT_DEVICE == ""
    assert defaults["schema_version"] == config_control.SCHEMA_VERSION
    first = config_control.sanitise_config({}, defaults)
    first["recents"].append("test.mp4")
    first["positions"]["test.mp4"] = 10.0
    second = config_control.sanitise_config({}, defaults)
    assert second["recents"] == []
    assert second["positions"] == {}
    assert defaults["recents"] == []
    assert defaults["positions"] == {}
