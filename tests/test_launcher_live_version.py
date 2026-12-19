"""Read-only launcher version identity: never confuse selected and running builds."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import version

ROOT = Path(__file__).resolve().parents[1]
LIVE = "a" * 40
SELECTED = "b" * 40


@pytest.fixture
def launcher(monkeypatch):
    spec = importlib.util.spec_from_file_location("sc_live_version", ROOT / "sc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "path", sys.path[:])
    return module


def tree(root, revision, patch):
    src = root / "src"
    src.mkdir(parents=True)
    (src / ".smoothcast-build").write_text(revision + "\n", encoding="ascii")
    (src / "version.py").write_text(
        f"MAJOR = 2\nMINOR = 6\nPATCH = {patch}\n", encoding="utf-8")


@pytest.fixture
def installation(tmp_path, monkeypatch):
    root = tmp_path / "smoothcast"
    selected = root / "releases" / SELECTED
    tree(selected, SELECTED, 690)
    monkeypatch.setitem(sys.modules, "launch", SimpleNamespace(
        gui_instances=lambda **kw: [123]))
    monkeypatch.setitem(sys.modules, "paths", SimpleNamespace(cache_dir=lambda: tmp_path))
    monkeypatch.setitem(sys.modules, "managed_activation", SimpleNamespace(
        ActivationError=ValueError, read_active=lambda _: {"current": SELECTED, "runtime": None},
        generation_shadowed=lambda _: False, verify_release=lambda *_: None))
    monkeypatch.setattr(version, "live_revision", lambda *_: LIVE)
    return root


def test_running_flat_build_wins_over_newer_selected_generation(launcher, installation):
    tree(installation, LIVE, 676)
    assert launcher._installed_version(installation) == "2.6.676"


def test_running_managed_build_wins_over_newer_flat_tree(launcher, installation):
    tree(installation, SELECTED, 690)
    tree(installation / "releases" / LIVE, LIVE, 676)
    assert launcher._installed_version(installation) == "2.6.676"


def test_missing_running_source_never_reports_selected_version(launcher, installation):
    tree(installation, SELECTED, 690)
    assert launcher._installed_version(installation) is None


def test_wrong_generation_marker_never_reports_its_version(launcher, installation):
    tree(installation / "releases" / LIVE, SELECTED, 691)
    assert launcher._installed_version(installation) is None


def test_without_live_receipt_reports_selected_build(launcher, installation, monkeypatch):
    monkeypatch.setattr(version, "live_revision", lambda *_: None)
    assert launcher._installed_version(installation) == "2.6.690"
