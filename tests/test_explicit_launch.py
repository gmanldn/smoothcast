"""Hermetic explicit sc.py recovery; never touch a real install or receiver."""
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import auto_update
import explicit_launch
import install_location
import managed_fetch
import portable_cache

TIP = "a" * 40
OLD = "b" * 40


@pytest.fixture
def world(tmp_path, monkeypatch):
    installed, stage, checkout = (tmp_path / name for name in ("installed", "stage", "checkout"))
    for root in (installed, stage, checkout):
        root.mkdir()
    (stage / "setup").mkdir()
    (stage / "setup/bootstrap.py").touch()
    calls = []
    monkeypatch.delenv(portable_cache.IN_CACHE_ENV, raising=False)
    monkeypatch.delenv(portable_cache.DISABLE_ENV, raising=False)
    monkeypatch.setattr(portable_cache, "resolve", lambda *_: portable_cache.Choice(stage, "fresh", TIP))
    monkeypatch.setattr(managed_fetch, "verify_stage", lambda *_: calls.append("verify"))
    monkeypatch.setattr(managed_fetch, "is_forward", lambda *_: True)
    state = {"revision": OLD}
    monkeypatch.setattr(auto_update, "selected_revision", lambda *_: state["revision"])
    monkeypatch.setattr(auto_update, "update_eligible", lambda *_: calls.append("qualified") or True)
    monkeypatch.setattr(explicit_launch, "_stop", lambda *_: calls.append("stop") or True)

    def install(*_):
        calls.append("install")
        state["revision"] = TIP

    monkeypatch.setattr(explicit_launch, "_install", install)
    return SimpleNamespace(installed=installed, stage=stage, checkout=checkout, calls=calls, state=state)


@pytest.mark.parametrize("target", ["linux", "macos", "windows"])
def test_cache_then_qualify_then_stop_then_install(world, target):
    assert explicit_launch.refresh(world.installed, target, world.checkout) == 0
    assert world.calls == ["verify", "qualified", "stop", "install"]


def test_unqualified_never_stops_existing_instance(world, monkeypatch):
    monkeypatch.setattr(auto_update, "update_eligible", lambda *_: False)
    assert explicit_launch.refresh(world.installed, "linux", world.checkout) is None
    assert world.calls == ["verify"]


def test_offline_without_cache_never_installs_checkout(world, monkeypatch):
    monkeypatch.setattr(portable_cache, "resolve", lambda *_: portable_cache.Choice(
        world.checkout, "checkout", None, "offline"))
    assert explicit_launch.refresh(world.installed, "linux", world.checkout) is None
    assert world.calls == []


def test_failed_stop_never_installs(world, monkeypatch):
    monkeypatch.setattr(explicit_launch, "_stop", lambda *_: False)
    assert explicit_launch.refresh(world.installed, "linux", world.checkout) == 1
    assert world.calls == ["verify", "qualified"]


def test_same_revision_repairs_instead_of_reactivating(world):
    world.state["revision"] = TIP
    assert explicit_launch.refresh(world.installed, "linux", world.checkout) == 0
    assert world.calls == ["verify", "stop", "install"]


def test_downgrade_never_stops_existing_instance(world, monkeypatch):
    monkeypatch.setattr(managed_fetch, "is_forward", lambda *_: False)
    assert explicit_launch.refresh(world.installed, "linux", world.checkout) is None
    assert world.calls == ["verify"]
