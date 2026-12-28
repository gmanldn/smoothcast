"""Hermetic explicit sc.py recovery; never touch a real install or receiver."""
from pathlib import Path
import os
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import auto_update
import explicit_launch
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
    monkeypatch.delenv("SMOOTHCAST_LATEST_DEVELOP_TIP", raising=False)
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
    assert os.environ.get("SMOOTHCAST_LATEST_DEVELOP_TIP") == TIP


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


def test_stop_child_imports_the_stage_through_pythonpath_not_sys_path_edits(tmp_path, monkeypatch):
    """#690/#3502: the stop child finds the *stage's* setup and src via PYTHONPATH.

    A real child interpreter runs the real code string against a fake stage
    whose fresh_start/launch report one instance that reset() clears.
    """
    stage, installed = tmp_path / "stage", tmp_path / "installed"
    (stage / "setup").mkdir(parents=True)
    (stage / "src").mkdir()
    installed.mkdir()
    (stage / "setup" / "fresh_start.py").write_text(
        "psutil = object()\ncleared = []\n"
        "def reset(found, src, *, strict_helpers=False, primary_check=None, installation_roots=()):\n"
        "    assert strict_helpers\n"
        "    import pathlib\n"
        "    assert pathlib.Path(src).name == 'src'\n"
        "    cleared.append(1)\n"
        "    return True\n", encoding="utf-8")
    (stage / "setup" / "launch.py").write_text(
        "import fresh_start, stage_marker\n"
        "APP_SCRIPTS = ('cast_control.py', 'sc_core_daemon.py')\n"
        "def gui_instances(all_installations=False, target=None):\n"
        "    return [] if fresh_start.cleared else ['old']\n", encoding="utf-8")
    (stage / "src" / "stage_marker.py").write_text("", encoding="utf-8")  # src is importable too
    (stage / "src" / "owner_arbitration.py").write_text(
        "def core_owns(): return False\ndef gtk_owns(): return False\n", encoding="utf-8")
    (stage / "src" / "startup_cleanup.py").touch()
    monkeypatch.setitem(sys.modules, "fresh_start", SimpleNamespace(psutil=object()))
    assert explicit_launch._stop(installed, stage) is True
    (stage / "setup" / "launch.py").write_text(
        "APP_SCRIPTS = ('cast_control.py', 'sc_core_daemon.py')\n"
        "def gui_instances(all_installations=False, target=None):\n    return ['still running']\n", encoding="utf-8")
    assert explicit_launch._stop(installed, stage) is False


def test_cached_fallback_does_not_claim_remote_freshness(world, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_LATEST_DEVELOP_TIP", OLD)
    monkeypatch.setattr(portable_cache, "resolve", lambda *_: portable_cache.Choice(
        world.stage, "cached", TIP, "offline"))
    assert explicit_launch.refresh(world.installed, "linux", world.checkout) == 0
    assert "SMOOTHCAST_LATEST_DEVELOP_TIP" not in os.environ


@pytest.mark.parametrize("blocked_root", ["installed", "previous"])
@pytest.mark.parametrize("malformed", [False, True])
def test_stop_defers_before_cleanup_for_pinned_runtime(tmp_path, monkeypatch, blocked_root, malformed):
    import managed_retire

    installed, previous = (tmp_path / name for name in ("installed", "previous"))
    for root in (installed, previous):
        root.mkdir()
    pin_dir = tmp_path / blocked_root / managed_retire.PIN_DIRECTORY
    pin_dir.mkdir()
    (pin_dir / TIP).write_text("malformed" if malformed else "", encoding="utf-8")

    def unexpected(*args, **kwargs):
        pytest.fail("cleanup must not run while playback protection is present")

    monkeypatch.setattr(explicit_launch, "cleanup_python", unexpected)
    assert explicit_launch._stop(installed, tmp_path / "stage", previous) is False
    assert (pin_dir / TIP).is_file()


def test_stop_defers_if_playback_admission_lock_is_busy(tmp_path, monkeypatch):
    import install_location

    installed = tmp_path / "installed"
    installed.mkdir()

    def unexpected(*args, **kwargs):
        pytest.fail("cleanup must not run while playback admission holds the lock")

    monkeypatch.setattr(explicit_launch, "cleanup_python", unexpected)
    with install_location.playback_runtime_lock(installed):
        assert explicit_launch._stop(installed, tmp_path / "stage") is False


@pytest.mark.parametrize("busy_root", ["installed", "previous"])
def test_stop_defers_while_a_bootstrap_owns_provisioning(tmp_path, monkeypatch, busy_root):
    import install_location

    installed, previous = (tmp_path / name for name in ("installed", "previous"))
    for root in (installed, previous):
        root.mkdir()
    monkeypatch.setattr(explicit_launch, "cleanup_python",
                        lambda *a, **kw: pytest.fail("cleanup must not run during a bootstrap"))
    with install_location.bootstrap_runtime_lock(tmp_path / busy_root):
        assert explicit_launch._stop(installed, tmp_path / "stage", previous) is False


def test_stop_holds_all_runtime_locks_until_cleanup_returns(tmp_path, monkeypatch):
    import install_location

    installed, previous = (tmp_path / name for name in ("installed", "previous"))
    for root in (installed, previous):
        root.mkdir()
    calls = []

    def cleanup(root, stage, *others, maintenance=False):
        assert (root, others, maintenance) == (installed, (previous,), True)
        for path in (installed, previous):
            for lock in (install_location.playback_runtime_lock,
                         install_location.bootstrap_runtime_lock):
                with pytest.raises(install_location.InstallBusy):
                    with lock(path):
                        pytest.fail(f"{lock.__name__} was not held")
        calls.append(root)
        return True

    monkeypatch.setattr(explicit_launch, "_stop_unpinned", cleanup)
    assert explicit_launch._stop(installed, tmp_path / "stage", previous, maintenance=True)
    assert calls == [installed]
    for path in (installed, previous):
        with install_location.playback_admission_lock(path):
            pass
