"""Check platform-gated frozen MPRIS collection without invoking PyInstaller."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest


SPEC = Path(__file__).resolve().parents[1] / "packaging" / "SmoothCast.spec"


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_frozen_mpris_collection_is_linux_only(platform):
    tree = ast.parse(SPEC.read_text(encoding="utf-8"))
    analysis = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "Analysis")
    imports = next(keyword.value for keyword in analysis.keywords
                   if keyword.arg == "hiddenimports")
    calls = []

    def collect(name):
        calls.append(name)
        return [name + ".test_module"]

    namespace = {"sys": SimpleNamespace(platform=platform),
                 "collect_submodules": collect, "catt_modules": [], "ytdlp_modules": []}
    result = eval(compile(ast.Expression(imports), str(SPEC), "eval"), namespace)
    assert ("dbus_fast" in calls) == (platform == "linux")
    assert ("dbus_fast.test_module" in result) == (platform == "linux")
    assert "pychromecast.test_module" in result
    assert not any(name == "gi" or name.startswith("gi.") or name == "cast_portal"
                   for name in result)
    excludes = next(keyword.value for keyword in analysis.keywords if keyword.arg == "excludes")
    assert {"gi", "gi_lazy"} <= set(ast.literal_eval(excludes))
    assert not any(keyword.arg == "hooksconfig" for keyword in analysis.keywords)
