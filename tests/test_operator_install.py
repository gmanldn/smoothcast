"""Operator installer tests use a fake archive, process cleanup and launcher."""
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
import operator_install
import portable_cache

TIP = "a" * 40


@pytest.fixture
def world(tmp_path, monkeypatch):
    root, source, stage = (tmp_path / name for name in ("install", "source", "stage"))
    for path in (root, source, stage):
        path.mkdir()
    (root / "pyproject.toml").write_text('name = "smoothcast"', encoding="utf-8")
    (root / "setup").mkdir()
    (root / "setup/bootstrap.py").touch()
    events = []
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(install_location, "previous_directory", lambda _: root)
    monkeypatch.setattr(install_location, "saved_directory", lambda _: root)
    monkeypatch.setattr(install_location, "select_directory", lambda *a, **k: root)
    monkeypatch.setattr(portable_cache, "resolve_install", lambda *a: portable_cache.Choice(stage, "fresh", TIP))
    monkeypatch.setattr(managed_fetch, "verify_stage", lambda *_: events.append("verify"))
    monkeypatch.setattr(auto_update, "selected_revision", lambda *_: TIP)
    monkeypatch.setattr(auto_update, "await_live_build", lambda *_: True)
    monkeypatch.setattr(explicit_launch, "_stop", lambda *a, **kw: events.append("stop") or True)
    import clean_recovery
    monkeypatch.setattr(clean_recovery, "quiesce_units", lambda *a: None)
    monkeypatch.setattr(auto_update, "install_timer", lambda *a: None)
    monkeypatch.setattr(explicit_launch, "_install", lambda *a, **k: events.append(("install", k["clean_runtime"])))
    monkeypatch.setattr(operator_install.subprocess, "run",
                        lambda *a, **k: events.append(("launch", a[0], k["env"])) or SimpleNamespace(returncode=0))
    import launch
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [])
    import install_summary
    monkeypatch.setattr(install_summary, "report", lambda *a, **kw: events.append("summary"))
    return SimpleNamespace(root=root, source=source, stage=stage, events=events)


@pytest.mark.parametrize("target", ["linux", "macos", "windows"])
def test_existing_install_verified_before_cleanup_and_launch(world, target):
    assert operator_install.run(target, world.source, yes=True, clean=True) == 0
    assert world.events[:3] == ["verify", "stop", ("install", True)]
    launch = world.events[3]
    assert launch[0] == "launch" and launch[1][1] == str(world.root / "sc.py")
    assert launch[2]["SMOOTHCAST_INSTALL_NONINTERACTIVE"] == "1"
    assert launch[2]["SMOOTHCAST_UPDATE_APPLIED"] == "1"
    assert world.events[-1] == "summary"


def test_opt_in_is_saved_after_install_before_launch(world, monkeypatch, capsys):
    monkeypatch.setattr(operator_install, "_enable_auto_updates",
                        lambda root: world.events.append(("consent", root)))
    assert operator_install.run("linux", world.source, yes=True, auto_updates=True) == 0
    assert world.events[:4] == ["verify", "stop", ("install", False), ("consent", world.root)]
    assert world.events[4][0] == "launch"
    assert "enabled; timer verified" in capsys.readouterr().out


def test_opt_in_failure_keeps_usable_install_but_reports_failure(world, monkeypatch, capsys):
    def fail(root):
        raise RuntimeError("timer unavailable")

    monkeypatch.setattr(operator_install, "_enable_auto_updates", fail)
    assert operator_install.run("linux", world.source, yes=True, auto_updates=True) == 1
    assert world.events[3][0] == "launch"
    assert world.events[-1] == "summary"
    output = capsys.readouterr()
    assert "automatic updates not confirmed" in output.err
    assert "enabled; timer verified" not in output.out


def test_opt_in_refuses_persistent_node_before_stopping_it(world, monkeypatch):
    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: True)
    assert operator_install.run("linux", world.source, yes=True, auto_updates=True) == 1
    assert world.events == ["verify"]


def test_offline_refuses_before_stop(world, monkeypatch, capsys):
    def fail(*args):
        raise managed_fetch.FetchError("HTTP 403 fetching api.github.com")
    monkeypatch.setattr(portable_cache, "resolve_install", fail)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 1
    assert not world.events
    assert "HTTP 403 fetching api.github.com" in capsys.readouterr().err


def test_installer_never_accepts_a_cached_fallback(world, monkeypatch):
    monkeypatch.setattr(portable_cache, "resolve_install",
                        lambda *a: portable_cache.Choice(world.stage, "cached", TIP))
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 1
    assert not world.events


def test_stop_failure_never_installs(world, monkeypatch):
    monkeypatch.setattr(explicit_launch, "_stop", lambda *a, **kw: False)
    assert operator_install.run("linux", world.source, yes=True) == 1
    assert world.events == ["verify"]


def test_launch_failure_does_not_report_success(world, monkeypatch):
    monkeypatch.setattr(operator_install.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    assert operator_install.run("linux", world.source, yes=True) == 1
    assert world.events == ["verify", "stop", ("install", False)]


def test_clean_runtime_restores_on_failure(tmp_path):
    root = tmp_path / "install"
    root.mkdir()
    venv = root / ".venv"
    venv.mkdir()
    (venv / "old").write_text("old", encoding="utf-8")
    with pytest.raises(RuntimeError):
        with explicit_launch._clean_runtime(root, True):
            assert not venv.exists()
            venv.mkdir()
            (venv / "new").touch()
            raise RuntimeError("simulated failure")
    assert (venv / "old").read_text(encoding="utf-8") == "old"
    assert not (venv / "new").exists()


def test_clean_install_preserves_existing_persistent_service(world, monkeypatch):
    registered = [True]

    def service(root, action):
        assert root == world.root
        world.events.append(action)
        registered[0] = action == "--enable"

    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: registered[0])
    monkeypatch.setattr(operator_install, "_service", service)
    monkeypatch.setattr(auto_update, "await_live_build",
                        lambda *a: world.events.append("verified-live") or True)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 0
    assert world.events[:6] == ["verify", "stop", "--disable", ("install", True),
                                "--enable", "verified-live"]
    assert registered[0]


def test_declined_service_maintenance_does_not_stop(world, monkeypatch):
    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: True)
    monkeypatch.setattr(operator_install, "_consent_bounce", lambda _: False)
    assert operator_install.run("linux", world.source, yes=True) == 1
    assert world.events == ["verify"]


def test_failed_install_restores_verified_previous_service(world, monkeypatch):
    registered = [True]

    def service(root, action):
        world.events.append(action)
        registered[0] = action == "--enable"

    def fail(*args, **kwargs):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: registered[0])
    monkeypatch.setattr(operator_install, "_service", service)
    monkeypatch.setattr(explicit_launch, "_install", fail)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 1
    assert world.events == ["verify", "stop", "--disable", "--enable"]
    assert registered[0]


def test_persistent_interactive_offer_precedes_service_enable(world, monkeypatch):
    registered = [True]
    def service(root, action):
        world.events.append(action)
        registered[0] = action == "--enable"
    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: registered[0])
    monkeypatch.setattr(operator_install, "_service", service)
    monkeypatch.setattr(operator_install, "_offer_lan_before_restore",
                        lambda root, **kw: world.events.append("offer-lan") or True)
    monkeypatch.setattr(auto_update, "await_live_build",
                        lambda *a: world.events.append("verified-live") or True)
    assert operator_install.run("linux", world.source, clean=True) == 0
    assert world.events[:7] == ["verify", "stop", "--disable", ("install", True),
                                "offer-lan", "--enable", "verified-live"]
    assert world.events[7][2]["SMOOTHCAST_LAN_OFFER_DONE"] == "1"


def test_pre_restore_offer_never_elevates_noninteractive(world, monkeypatch):
    monkeypatch.setattr(operator_install.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert not operator_install._offer_lan_before_restore(world.root, yes=False)
    monkeypatch.setattr(operator_install.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    assert not operator_install._offer_lan_before_restore(world.root, yes=True)
    assert not world.events


def test_optional_helper_failure_does_not_block_restore(world, monkeypatch):
    import subprocess
    monkeypatch.setattr(operator_install.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    def failed(*a, **kw):
        raise subprocess.TimeoutExpired("helper", 300)
    monkeypatch.setattr(operator_install.subprocess, "run", failed)
    assert operator_install._offer_lan_before_restore(world.root, yes=False)


def test_prune_runtime_backups_removes_only_owned(tmp_path):
    root = tmp_path / "install"
    root.mkdir()
    (root / ".venv").mkdir()
    (root / ".venv" / "old").touch()
    with explicit_launch._clean_runtime(root, True):
        (root / ".venv").mkdir()
    owned = list(tmp_path.glob(explicit_launch.BACKUP_PREFIX + "*"))
    assert len(owned) == 1
    other_root = tmp_path / "other"
    other = tmp_path / (explicit_launch.BACKUP_PREFIX + "other")
    other.mkdir()
    (other / explicit_launch.BACKUP_OWNER).write_text(str(other_root), encoding="utf-8")
    legacy = tmp_path / (explicit_launch.BACKUP_PREFIX + "legacy")
    legacy.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").touch()
    link = tmp_path / (explicit_launch.BACKUP_PREFIX + "link")
    link.symlink_to(victim, target_is_directory=True)
    assert explicit_launch.prune_runtime_backups(root) == owned
    assert not owned[0].exists()
    assert other.exists() and legacy.exists() and (victim / "keep").exists() and link.is_symlink()
    assert (root / ".venv").is_dir()
    assert explicit_launch.prune_runtime_backups(root) == []


def test_launch_success_prunes_owned_backups(world, monkeypatch):
    seen = []
    monkeypatch.setattr(explicit_launch, "prune_runtime_backups", lambda r: seen.append(r) or [])
    assert operator_install.run("linux", world.source, yes=True) == 0
    assert seen == [world.root]


def test_successful_launch_without_exact_live_sha_is_failure(world, monkeypatch):
    monkeypatch.setattr(auto_update, "await_live_build", lambda *_: False)
    pruned = []
    monkeypatch.setattr(explicit_launch, "prune_runtime_backups", lambda r: pruned.append(r))
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 1
    assert world.events[:3] == ["verify", "stop", ("install", True)]
    assert "summary" not in world.events and not pruned


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.parametrize("old_name", ["SmoothCast", "legacy-smoothcast"])
def test_clean_after_uninstall_stops_known_old_root_and_rebuilds(world, monkeypatch, available, old_name):
    old = world.root.parent / old_name
    new = world.root.parent / "smoothcast"
    monkeypatch.setattr(install_location, "saved_directory", lambda _: old)
    monkeypatch.setattr(install_location, "previous_directory", lambda _: None)
    monkeypatch.setattr(install_location, "select_directory", lambda *a, **kw: new)
    monkeypatch.setattr(explicit_launch, "cleanup_python", lambda *a, **kw: Path(sys.executable) if available else None)
    monkeypatch.setattr(explicit_launch, "_stop", lambda *a, **kw: world.events.append(("stop", a)) or True)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 0
    # Windows aliases differ only in spelling, not in the process root.
    # A distinct saved installation must still be included on every platform.
    roots = (new, world.stage) if old.resolve() == new.resolve() else (new, world.stage, old)
    stop = ("stop", roots)
    install = ("install", True)
    assert world.events[:3] == (["verify", stop, install] if available else ["verify", install, stop])


def test_clean_never_waits_on_install_lifetime_lock(world, monkeypatch):
    from contextlib import contextmanager
    import clean_recovery
    monkeypatch.setattr(install_location, "wait_install_idle", lambda *a, **kw: pytest.fail("passive wait"))
    monkeypatch.setattr(clean_recovery, "quiesce_units", lambda *a: world.events.append("quiesce"))
    @contextmanager
    def lock(root):
        assert world.events[:3] == ["verify", "quiesce", "stop"]
        world.events.append("lock")
        yield
    monkeypatch.setattr(install_location, "update_lock", lock)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 0
    assert world.events[:5] == ["verify", "quiesce", "stop", "lock", ("install", True)]


@pytest.mark.parametrize("phase", ["tip", "ancestry"])
def test_rate_limit_uses_verified_git_before_stopping(world, monkeypatch, capsys, phase):
    import installer_git
    previous = "b" * 40
    def limited(*a, **kw):
        raise managed_fetch.RateLimitError(403, {"X-RateLimit-Remaining": "0"})
    if phase == "tip":
        monkeypatch.setattr(portable_cache, "resolve_install", limited)
    else:
        monkeypatch.setattr(managed_fetch, "is_forward", limited)
    revisions = iter((previous, TIP))
    monkeypatch.setattr(auto_update, "selected_revision", lambda *_: next(revisions))
    def fallback(root, old, **kw):
        assert old == previous
        assert not world.events
        return world.stage, TIP
    monkeypatch.setattr(installer_git, "acquire", fallback)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 0
    assert world.events[:3] == ["verify", "stop", ("install", True)]
    assert "official HTTPS Git" in capsys.readouterr().out


def test_exhausted_quota_and_failed_git_are_safe_and_actionable(world, monkeypatch, capsys):
    import installer_git
    def limited(*a, **kw):
        raise managed_fetch.RateLimitError(403, {"X-RateLimit-Remaining": "0"})
    def missing(*a, **kw):
        raise managed_fetch.FetchError("Git is not installed")
    monkeypatch.setattr(portable_cache, "resolve_install", limited)
    monkeypatch.setattr(installer_git, "acquire", missing)
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 1
    assert not world.events
    error = capsys.readouterr().err
    assert "Git is not installed" in error and "Retry after the quota resets" in error


@pytest.mark.parametrize("clean,persistent", [(True, False), (True, True), (False, True)])
@pytest.mark.parametrize("malformed", [False, True])
def test_playback_pin_blocks_service_maintenance(world, monkeypatch, clean, persistent, malformed):
    import clean_recovery
    import managed_retire

    pins = world.root / managed_retire.PIN_DIRECTORY
    pins.mkdir()
    (pins / TIP).write_text("invalid" if malformed else "", encoding="utf-8")
    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: persistent)
    monkeypatch.setattr(operator_install, "_consent_bounce", lambda _: True)

    def forbidden(*args, **kwargs):
        pytest.fail("service maintenance must not run with a pinned or uncertain runtime")

    monkeypatch.setattr(clean_recovery, "quiesce_units", forbidden)
    monkeypatch.setattr(operator_install, "_service", forbidden)
    assert operator_install.run("linux", world.source, yes=True, clean=clean) == 1
    assert world.events == ["verify"]
    assert (pins / TIP).is_file()


@pytest.mark.parametrize("clean,persistent", [(True, False), (False, True)])
def test_service_maintenance_holds_runtime_admission(world, monkeypatch, clean, persistent):
    import clean_recovery

    registered = [persistent]
    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: registered[0])
    monkeypatch.setattr(operator_install, "_consent_bounce", lambda _: True)

    def check_locked():
        for lock in (install_location.playback_runtime_lock, install_location.bootstrap_runtime_lock):
            with pytest.raises(install_location.InstallBusy):
                with lock(world.root):
                    pytest.fail(f"{lock.__name__} was not fenced")
        world.events.append("maintenance-fenced")

    def quiesce(*args):
        check_locked()

    def service(root, action):
        if action == "--disable":
            check_locked()
        registered[0] = action == "--enable"

    monkeypatch.setattr(clean_recovery, "quiesce_units", quiesce)
    monkeypatch.setattr(operator_install, "_service", service)
    assert operator_install.run("linux", world.source, yes=True, clean=clean) == 0
    assert world.events.count("maintenance-fenced") == 1
    with install_location.playback_admission_lock(world.root):
        pass


@pytest.mark.parametrize("clean,persistent", [(True, False), (True, True), (False, True)])
def test_running_bootstrap_blocks_service_maintenance(world, monkeypatch, clean, persistent):
    """A bootstrap owns provisioning alone; its parent may be gone (#8848)."""
    import clean_recovery

    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: persistent)
    monkeypatch.setattr(operator_install, "_consent_bounce", lambda _: True)
    touched = []
    monkeypatch.setattr(clean_recovery, "quiesce_units", lambda *a: touched.append("quiesce"))
    monkeypatch.setattr(operator_install, "_service", lambda *a: touched.append("service"))
    with install_location.bootstrap_runtime_lock(world.root):
        assert operator_install.run("linux", world.source, yes=True, clean=clean) == 1
    assert touched == [] and world.events == ["verify"]


def test_declined_clean_persistent_maintenance_does_not_quiesce(world, monkeypatch):
    import clean_recovery

    monkeypatch.setattr(install_location, "boot_service_registered", lambda _: True)
    monkeypatch.setattr(operator_install, "_consent_bounce", lambda _: False)
    monkeypatch.setattr(clean_recovery, "quiesce_units",
                        lambda *args: pytest.fail("quiesce ran before consent"))
    assert operator_install.run("linux", world.source, yes=True, clean=True) == 1
    assert world.events == ["verify"]


def test_multi_root_admission_releases_earlier_lock_on_provisioning_contention(tmp_path):
    first, second = (tmp_path / name for name in ("a", "b"))
    with install_location.bootstrap_runtime_lock(second):
        with pytest.raises(install_location.InstallBusy):
            with install_location.unpinned_playback_runtimes(first, second):
                pytest.fail("maintenance admitted during a bootstrap")
        with install_location.playback_admission_lock(first):
            pass


def test_multi_root_admission_releases_earlier_lock_on_contention(tmp_path):
    first, second = (tmp_path / name for name in ("a", "b"))
    with install_location.playback_runtime_lock(second):
        with pytest.raises(install_location.InstallBusy):
            with install_location.unpinned_playback_runtimes(first, second):
                pytest.fail("maintenance admitted despite conflicting runtime lock")
        with install_location.playback_admission_lock(first):
            pass
