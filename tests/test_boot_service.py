"""Offline systemd registration and boot interlock; no real service starts."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import boot_service
import install_location
import launch

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user service")


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "installed"
    root.mkdir()
    config = tmp_path / "config"
    monkeypatch.setattr(boot_service, "validate_root", lambda root: None)
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [])
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout="yes\n")
    return root, config, calls, run


def test_registration_requires_linger_and_has_bounded_restart_policy(world):
    root, config, calls, run = world
    boot_service.enable(root, config=config, python="/usr/bin/python3", run=run)
    unit = boot_service.unit_path(config).read_text()
    assert "Type=exec" in unit and "Restart=on-failure" in unit
    assert "RestartPreventExitStatus=3" in unit and "KillMode=mixed" in unit
    assert "RestartSec=2s" in unit and "StartLimitIntervalSec=60" in unit
    assert "StartLimitBurst=8" in unit
    assert "SMOOTHCAST_BOOT_FOREGROUND=1" in unit
    assert "boot_service.py" in unit and "--run" in unit
    assert (root / install_location.BOOT_SERVICE_MARKER).read_bytes() == boot_service.MARKER
    assert calls[-3:] == [
        ["systemctl", "--user", "enable", "--now", boot_service.UNIT],
        ["systemctl", "--user", "is-enabled", "--quiet", boot_service.UNIT],
        ["systemctl", "--user", "is-active", "--quiet", boot_service.UNIT]]
    boot_service.disable(root, config=config, run=run)
    assert calls[-1] == ["systemctl", "--user", "disable", "--now", boot_service.UNIT]
    assert not install_location.boot_service_registered(root)


def test_linger_refusal_does_not_register(world):
    root, config, _, _ = world
    with pytest.raises(OSError, match="enable-linger"):
        boot_service.enable(root, config=config, run=lambda *a, **kw: SimpleNamespace(stdout="no"))
    assert not install_location.boot_service_registered(root)
    assert not boot_service.unit_path(config).exists()


def test_active_primary_refuses_registration(world, monkeypatch):
    root, config, _, run = world
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [123])
    with pytest.raises(OSError, match="existing SmoothCast primary"):
        boot_service.enable(root, config=config, run=run)
    assert not install_location.boot_service_registered(root)


def test_failed_activation_keeps_maintenance_fence(world):
    root, config, _, run = world
    def failed(command, **kw):
        if "enable" in command:
            raise subprocess.CalledProcessError(1, command)
        return run(command, **kw)
    with pytest.raises(subprocess.CalledProcessError):
        boot_service.enable(root, config=config, run=failed)
    assert install_location.boot_service_registered(root)
    with pytest.raises(install_location.InstallBusy):
        with install_location.update_lock(root):
            pytest.fail("unfenced update")


def test_service_uses_foreground_boot_and_holds_both_locks(world, monkeypatch):
    root, config, _, run = world
    boot_service.enable(root, config=config, run=run)
    # Restore these after run_service sets the real environment.
    for key in ("SMOOTHCAST_LAUNCH", "SMOOTHCAST_NO_BROWSER", "SMOOTHCAST_BOOT_FOREGROUND"):
        monkeypatch.delenv(key, raising=False)
    def start(args):
        import os
        assert args == ["--boot"]
        assert os.environ["SMOOTHCAST_BOOT_FOREGROUND"] == "1"
        assert os.environ["SMOOTHCAST_PNODE_STAGE_OWNER"] == "1"
        with pytest.raises(install_location.InstallBusy):
            install_location.check_install_idle(root, allow_update=True)
        return 75
    assert boot_service.run_service(root, start=start) == 75


def test_unit_for_different_installation_never_overwritten(world):
    root, config, calls, run = world
    path = boot_service.unit_path(config)
    path.parent.mkdir(parents=True)
    path.write_text("unrelated service")
    with pytest.raises(OSError, match="another installation"):
        boot_service.enable(root, config=config, run=run)
    assert not calls and path.read_text() == "unrelated service"


def test_registered_service_prevents_older_updater_dispatch(world, monkeypatch):
    import auto_update

    root, config, _, run = world
    boot_service.enable(root, config=config, run=run)
    monkeypatch.setattr(auto_update, "setting_requires_ci", lambda _: True)
    monkeypatch.setattr(auto_update, "dispatch_managed_timer",
                        lambda _: pytest.fail("must not dispatch old managed updater"))
    assert auto_update.main(["--run", "--installed", str(root)]) == 0


def test_partial_registration_recovery_requires_positive_absence(world):
    root, config, _, _ = world
    marker = root / install_location.BOOT_SERVICE_MARKER
    marker.write_bytes(boot_service.MARKER)
    with pytest.raises(OSError, match="keeping maintenance fence"):
        boot_service.disable(root, config=config, run=lambda *a, **kw:
                             SimpleNamespace(stdout="LoadState=loaded\nActiveState=active\n"))
    assert marker.is_file()
    boot_service.disable(root, config=config, run=lambda *a, **kw:
                         SimpleNamespace(stdout="LoadState=not-found\nActiveState=inactive\n"))
    assert not marker.exists()


def test_supervisor_only_activates_verified_cached_candidate(world, monkeypatch, tmp_path):
    import auto_update as updater
    import managed_activation
    root, _, _, _ = world
    old, tip = "a" * 40, "b" * 40
    stage_root = tmp_path / "stages"
    events = []
    monkeypatch.setattr(updater, "setting_enabled", lambda _: True)
    monkeypatch.setattr(updater, "service_stage_root", lambda: stage_root)
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": tip})
    monkeypatch.setattr(updater, "selected_revision", lambda _: old)
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *_: False)
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: None)
    monkeypatch.setattr(updater, "latest_tip", lambda: tip)
    monkeypatch.setattr(updater, "validate_staged", lambda stage, sha, previous:
                        stage == stage_root / tip[:12] and sha == tip and previous == old)
    monkeypatch.setattr(updater, "health_probe", lambda *a, **kw: True)
    monkeypatch.setattr(updater, "install_generation", lambda *a, **kw: events.append("switch") or True)
    monkeypatch.setattr(updater, "defer_managed_switch", lambda *a, **kw: events.append("defer") or True)
    monkeypatch.setattr(updater, "rollback_managed_switch", lambda *a, **kw: events.append("rollback"))
    assert updater.activate_service_stage(root)
    assert events == ["switch", "defer"]
    events.clear()
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [123])
    assert not updater.activate_service_stage(root)
    assert not events
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [])
    monkeypatch.setattr(updater, "latest_tip", lambda: "c" * 40)
    assert not updater.activate_service_stage(root)
    assert not events
    monkeypatch.setattr(updater, "latest_tip", lambda: tip)
    monkeypatch.setattr(updater, "defer_managed_switch", lambda *a, **kw: False)
    assert not updater.activate_service_stage(root)
    assert events == ["switch", "rollback"]


def test_service_bounce_attempt_is_durable_and_rate_limited(world, monkeypatch, tmp_path):
    import auto_update as updater
    import managed_activation

    root, _, _, _ = world
    stage = tmp_path / "stages"
    tip, next_tip = "b" * 40, "c" * 40
    now = [1000]
    candidate = [tip]
    blocked = [False]
    enabled = [True]
    monkeypatch.setattr(updater, "setting_enabled", lambda _: enabled[0])
    monkeypatch.setattr(updater, "selected_revision", lambda _: "a" * 40)
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": candidate[0]})
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *_: blocked[0])
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: None)
    monkeypatch.setattr(updater.time, "time", lambda: now[0])

    assert updater.claim_service_bounce(root, stage, tip)
    assert not updater.claim_service_bounce(root, stage, tip)
    now[0] += 120
    assert not updater.claim_service_bounce(root, stage, tip)
    candidate[0] = next_tip
    blocked[0] = True
    assert not updater.claim_service_bounce(root, stage, next_tip)
    blocked[0] = False
    enabled[0] = False
    assert not updater.claim_service_bounce(root, stage, next_tip)
    enabled[0] = True
    assert updater.claim_service_bounce(root, stage, next_tip)
    assert not updater.claim_service_bounce(root, stage, next_tip)


def test_supervisor_lock_proof_requires_both_exact_inodes_and_owner(tmp_path):
    import os
    import install_location
    if os.name != "posix":
        pytest.skip("POSIX flock proof")
    root = tmp_path / "installed"
    proc = tmp_path / "proc"
    proc.mkdir()
    lock = install_location._lock_path(root)
    update = lock.with_name(lock.name + ".update")
    lock.touch()
    update.touch()
    def row(path, pid):
        info = path.stat()
        return (f"1: FLOCK ADVISORY WRITE {pid} "
                f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino} 0 EOF\n")
    (proc / "locks").write_text(row(lock, 42) + row(update, 99))
    assert not install_location.supervisor_holds_boot_locks(root, 42, proc_root=proc)
    (proc / "locks").write_text(row(lock, 42) + row(update, 42))
    assert install_location.supervisor_holds_boot_locks(root, 42, proc_root=proc)
    assert not install_location.supervisor_holds_boot_locks(root, 99, proc_root=proc)
    update.unlink()
    update.symlink_to(lock)
    assert not install_location.supervisor_holds_boot_locks(root, 42, proc_root=proc)
