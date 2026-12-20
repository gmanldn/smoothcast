"""Stable OS-facing identity can be read without GTK."""
from pathlib import Path
import subprocess
import sys

from smoothcast_assets import APP_ID, APP_NAME, ICON_NAME


def test_identity_is_stable():
    assert APP_ID == ICON_NAME == "local.cast-control"
    assert APP_NAME == "SmoothCast"


def test_identity_import_without_gui():
    src = Path(__file__).resolve().parents[1] / "src"
    code = """
import sys

class RejectGUI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "gi" or fullname.startswith("gi.") or fullname == "cast_widgets":
            raise AssertionError("GUI dependency: " + fullname)
        return None

sys.meta_path.insert(0, RejectGUI())
from smoothcast_assets import APP_ID, APP_NAME, ICON_NAME, icon_path
assert APP_ID == ICON_NAME == "local.cast-control"
assert APP_NAME == "SmoothCast"
assert icon_path().name == ICON_NAME + ".png"
"""
    subprocess.run([sys.executable, "-c", code], cwd=src, check=True, timeout=15)
