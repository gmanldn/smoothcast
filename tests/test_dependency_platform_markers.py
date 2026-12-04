"""dbus-fast (Linux MPRIS only) never enters the Windows or macOS dependency set (#961).

The Windows PyInstaller build failed building a dbus-fast wheel (WinError 2) before the
marker existed. Evaluate the declared markers per platform, not just their spelling.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

# tomllib is 3.11+; the declared markers do not depend on the interpreter, and the
# 3.11+ jobs on every OS still evaluate them (same convention as test_gen_sbom).
tomllib = pytest.importorskip("tomllib", reason="tomllib is 3.11+")
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import bootstrap  # noqa: E402

PLATFORMS = {"linux": "Linux", "win32": "Windows", "darwin": "Darwin"}


def _declared() -> dict[str, list[str]]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    sets = {"dependencies": project["dependencies"], "bootstrap": list(bootstrap.PIP_PACKAGES)}
    sets.update({f"extra:{k}": v for k, v in project.get("optional-dependencies", {}).items()})
    return sets


def _installed_names(specs: list[str], sys_platform: str) -> set[str]:
    env = {"sys_platform": sys_platform, "platform_system": PLATFORMS[sys_platform], "extra": ""}
    names = set()
    for spec in specs:
        req = Requirement(spec)
        if req.marker is None or req.marker.evaluate(env):
            names.add(req.name.lower().replace("_", "-"))
    return names


@pytest.mark.parametrize("sys_platform", ["win32", "darwin"])
def test_windows_and_macos_never_install_dbus_fast(sys_platform):
    for label, specs in _declared().items():
        assert "dbus-fast" not in _installed_names(specs, sys_platform), (label, sys_platform)


def test_linux_still_gets_dbus_fast_where_it_is_declared():
    declared = _declared()
    assert "dbus-fast" in _installed_names(declared["dependencies"], "linux")
    assert "dbus-fast" in _installed_names(declared["extra:mpris"], "linux")
    assert "dbus-fast" in _installed_names(declared["bootstrap"], "linux")


def test_mpris_backend_is_unavailable_off_linux_without_touching_dbus_fast(monkeypatch):
    sys.path.insert(0, str(ROOT / "src"))
    import mpris_service

    monkeypatch.setitem(sys.modules, "dbus_fast", None)  # any import attempt would raise
    monkeypatch.setattr(mpris_service, "_session_bus_present", lambda: True)
    for system in ("Windows", "Darwin"):
        assert mpris_service.available(system=system) is False
