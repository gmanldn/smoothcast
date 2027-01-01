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
    lines = unit.splitlines()
    assert "RestartSec=2s" in lines and "StartLimitIntervalSec=60" in lines
    assert "StartLimitBurst=8" in lines
    assert "Environment=PYTHONPATH=setup:src" in lines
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
        monkeypatch.setenv(key, "")  # delenv alone records no undo for an absent key
        monkeypatch.delenv(key)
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


def test_unit_from_a_removed_installation_is_adopted(world, tmp_path):
    # A clean reinstall at the default path must preserve registration when the
    # previous unit points at a deleted legacy install (#3857).
    root, config, calls, run = world
    path = boot_service.unit_path(config)
    path.parent.mkdir(parents=True)
    path.write_text(f"{boot_service._ROOT_PREFIX}{tmp_path / 'removed'}\n")
    boot_service.enable(root, config=config, python="/usr/bin/python3", run=run)
    assert path.read_text().splitlines()[:1] == [f"{boot_service._ROOT_PREFIX}{root.resolve()}"]
    assert install_location.boot_service_registered(root)


def test_unit_for_a_live_installation_is_never_overwritten(world, tmp_path):
    root, config, calls, run = world
    other = tmp_path / "other"
    other.mkdir()
    path = boot_service.unit_path(config)
    path.parent.mkdir(parents=True)
    path.write_text(f"{boot_service._ROOT_PREFIX}{other}\n")
    with pytest.raises(OSError, match="another installation"):
        boot_service.enable(root, config=config, run=run)
    assert not calls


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


def _prepare_world(monkeypatch, tmp_path, root, events, *, probe_ok=True):
    import auto_update as updater
    import managed_activation
    old, tip = "a" * 40, "b" * 40
    stage_root = tmp_path / "stages"
    stage_root.mkdir()
    monkeypatch.setattr(updater, "setting_enabled", lambda _: True)
    monkeypatch.setattr(updater, "service_stage_root", lambda: stage_root)
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": tip})
    monkeypatch.setattr(updater, "selected_revision", lambda _: old)
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *_: False)
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: None)
    monkeypatch.setattr(managed_activation, "verify_release", lambda *_: events.append("verify"))
    monkeypatch.setattr(updater, "latest_tip", lambda: tip)
    monkeypatch.setattr(updater, "validate_staged", lambda *a, **kw: events.append("validate") or True)
    monkeypatch.setattr(updater, "health_probe", lambda *a, **kw: events.append("probe") or probe_ok)
    monkeypatch.setattr(updater, "prepare_generation", lambda *a, **kw: events.append("export") or True)
    monkeypatch.setattr(updater, "install_generation", lambda *a, **kw: events.append("switch") or True)
    monkeypatch.setattr(updater, "defer_managed_switch", lambda *a, **kw: events.append("defer") or True)
    monkeypatch.setattr(updater, "rollback_managed_switch", lambda *a, **kw: events.append("rollback"))
    return updater, stage_root, old, tip


def test_restart_window_performs_no_staging_work_when_prepared(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)
    assert updater.prepare_service_candidate(root, stage_root, tip)
    assert events == ["validate", "probe", "export", "verify"]  # all before the bounce
    events.clear()
    assert updater.activate_service_stage(root)
    # Only the cheap release verification and the generation switch remain.
    assert events == ["verify", "switch", "defer"]
    assert "export" not in events and "validate" not in events and "probe" not in events


def test_unprepared_candidate_still_stages_in_window(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)
    assert updater.activate_service_stage(root)
    assert events == ["validate", "probe", "switch", "defer"]  # unchanged fallback, nothing skipped


def test_prepared_receipt_for_another_baseline_or_tip_is_ignored(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)
    assert updater.prepare_service_candidate(root, stage_root, tip)
    events.clear()
    monkeypatch.setattr(updater, "selected_revision", lambda _: "c" * 40)  # baseline moved
    assert updater.activate_service_stage(root)
    assert events[:2] == ["validate", "probe"]
    import managed_activation
    events.clear()
    monkeypatch.setattr(updater, "selected_revision", lambda _: old)

    def tampered(*_):
        raise managed_activation.ActivationError("release changed")
    monkeypatch.setattr(managed_activation, "verify_release", tampered)
    assert updater.activate_service_stage(root)
    assert events[:2] == ["validate", "probe"]  # unverifiable release: full work again


def test_prepare_service_candidate_refuses_unsafe_or_failed_work(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events, probe_ok=False)
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    assert "export" not in events and not (stage_root / updater.PREPARED_RECEIPT).exists()
    monkeypatch.setattr(updater, "health_probe", lambda *a, **kw: True)
    monkeypatch.setattr(updater, "prepare_generation", lambda *a, **kw: False)
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    monkeypatch.setattr(updater, "prepare_generation", lambda *a, **kw: True)
    monkeypatch.setattr(updater, "setting_enabled", lambda _: False)
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    monkeypatch.setattr(updater, "setting_enabled", lambda _: True)
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": "d" * 40})
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    assert not (stage_root / updater.PREPARED_RECEIPT).exists()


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


def _real_release_world(monkeypatch, tmp_path, root, events, *, real_export=False):
    """_prepare_world with the real hash-verified release export instead of stubs (#4070 hardening)."""
    import hashlib
    import managed_activation
    import managed_generations
    import auto_update
    real_verify, real_prepare = managed_activation.verify_release, auto_update.prepare_generation
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)
    monkeypatch.setattr(managed_activation, "verify_release", real_verify)
    root.chmod(0o700)  # the release store requires a private installation root
    source = tmp_path / "candidate"
    (source / "src").mkdir(parents=True)
    body = b"print('new generation')\n"
    (source / "src" / "app.py").write_bytes(body)
    entries = {"src/app.py": {"size": len(body), "sha256": hashlib.sha256(body).hexdigest()}}

    def export(installed, stage, commit, log=print):
        events.append("export")
        managed_generations.stage_local_snapshot(installed, source, commit, entries)
        return True
    monkeypatch.setattr(updater, "prepare_generation", real_prepare if real_export else export)
    return updater, stage_root, old, tip, root / "releases" / tip


def test_tampered_prepared_release_forces_the_full_window_path(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip, release = _real_release_world(monkeypatch, tmp_path, root, events)
    assert updater.prepare_service_candidate(root, stage_root, tip)
    release.joinpath("src", "app.py").chmod(0o600)
    release.joinpath("src", "app.py").write_bytes(b"print('evil generation')\n")  # same size, other hash
    events.clear()
    assert updater.activate_service_stage(root)  # full path ran; tampered release is never trusted as prepared
    assert events[:2] == ["validate", "probe"]
    assert not updater._prepared_for_window(root, stage_root, tip, old)


def test_extra_file_in_prepared_release_is_not_trusted(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip, release = _real_release_world(monkeypatch, tmp_path, root, events)
    assert updater.prepare_service_candidate(root, stage_root, tip)
    release.joinpath("src", "extra.py").write_text("import os\n")
    assert not updater._prepared_for_window(root, stage_root, tip, old)


def test_partial_release_directory_is_never_reported_prepared(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip, release = _real_release_world(monkeypatch, tmp_path, root, events, real_export=True)
    (release / "src").mkdir(parents=True)  # an interrupted export left a directory with no manifest
    (release / "src" / "app.py").write_text("half")
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    assert not (stage_root / updater.PREPARED_RECEIPT).exists()
    assert not updater._prepared_for_window(root, stage_root, tip, old)


def test_disk_full_during_export_leaves_no_receipt_and_no_release(world, monkeypatch, tmp_path):
    import errno
    import managed_generations
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip, release = _real_release_world(monkeypatch, tmp_path, root, events)

    def full(*_a, **_k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(managed_generations, "_copy_one", full)
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    assert not (stage_root / updater.PREPARED_RECEIPT).exists()
    assert not release.exists()
    assert not list((root / "releases").glob("*"))  # no half-built staging directory left


def test_stale_receipt_after_develop_moved_is_ignored(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)
    assert updater.prepare_service_candidate(root, stage_root, tip)
    newer = "e" * 40
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": newer})
    monkeypatch.setattr(updater, "latest_tip", lambda: newer)
    events.clear()
    assert updater.activate_service_stage(root)
    assert events[:2] == ["validate", "probe"]  # a receipt for the older tip never short-cuts the newer one


@pytest.mark.parametrize("case", ["already_running", "retry_blocked", "pending_transaction", "bad_sha"])
def test_prepare_refuses_candidates_the_bounce_would_refuse(world, monkeypatch, tmp_path, case):
    import managed_activation
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)
    if case == "already_running":
        monkeypatch.setattr(updater, "selected_revision", lambda _: tip)
    elif case == "retry_blocked":
        monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *_: True)
    elif case == "pending_transaction":
        monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: {"to": tip})
    else:
        tip = "not-a-sha"
        monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": tip})
    assert not updater.prepare_service_candidate(root, stage_root, tip)
    assert not (stage_root / updater.PREPARED_RECEIPT).exists()
    assert "export" not in events


def test_export_failure_means_no_receipt_so_no_bounce(world, monkeypatch, tmp_path):
    root, _, _, _ = world
    events = []
    updater, stage_root, old, tip = _prepare_world(monkeypatch, tmp_path, root, events)

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(updater, "prepare_generation", full)
    assert updater.prepare_service_candidate(root, stage_root, tip) is False
    assert not (stage_root / updater.PREPARED_RECEIPT).exists()


def test_boot_registration_retires_only_its_legacy_timer(world):
    import auto_update
    root, config, calls, run = world
    auto_update.install_timer(root, home=config, python="py", enable=False)
    boot_service.enable(root, config=config, run=run)
    retire = ["systemctl", "--user", "disable", "--now", "smoothcast-update.timer"]
    assert calls.count(retire) == 1
    assert calls.index(retire) < calls.index(["systemctl", "--user", "enable", "--now", boot_service.UNIT])
    assert auto_update.install_timer(root, home=config, run=run) == []
    assert calls.count(retire) == 1


def test_boot_registration_leaves_other_installations_timer_alone(world, tmp_path):
    import auto_update
    root, config, calls, run = world
    other = tmp_path / "another-installation"
    auto_update.install_timer(other, home=config, python="py", enable=False)
    boot_service.enable(root, config=config, run=run)
    assert ["systemctl", "--user", "disable", "--now", "smoothcast-update.timer"] not in calls


def _agent_launch_fixture(root, monkeypatch):
    import cast_agent_service as service

    commit = "a" * 40
    release = root / "releases" / commit
    (release / "src").mkdir(parents=True)
    (release / "src" / "cast_agent.py").write_text("# fake-only entry")
    python = root / ".venv" / "bin" / "python"
    active = {"current": commit, "previous": None, "seq": 1, "runtime": {}}
    monkeypatch.setattr(service.ma, "read_active", lambda _: dict(active))
    monkeypatch.setattr(service.ma, "generation_shadowed", lambda _: False)
    monkeypatch.setattr(service.managed_startup, "_generation_launch",
                        lambda *args, **kwargs: (python, release / "src/sc_core_daemon.py"))
    return service, commit, release, python, active


def test_independent_agent_service_is_pinned_and_not_linked_to_core(world, monkeypatch):
    root, _, calls, run = world
    service, commit, release, python, _ = _agent_launch_fixture(root, monkeypatch)
    service.start_experimental_agent(root, commit, run=run)
    command, = calls
    assert command[:3] == ["systemd-run", "--user", "--unit=smoothcast-cast-agent.service"]
    assert "--property=Restart=no" in command
    assert "--property=KillMode=mixed" in command
    assert not any("PartOf=" in arg or "BindsTo=" in arg or "smoothcast-core.service" in arg
                   for arg in command)
    assert "--working-directory=" + str(release) in command
    assert command[-7:] == ["--", str(python), "-E", "-s", "-B", "-u",
                            str(release / "src/cast_agent.py")]


def test_agent_manager_failure_does_not_retry_or_fall_back(world, monkeypatch):
    root, _, _, _ = world
    service, commit, _, _, _ = _agent_launch_fixture(root, monkeypatch)
    calls = []

    def fail(command, **kwargs):
        calls.append(command)
        raise subprocess.TimeoutExpired(command, 15)

    with pytest.raises(subprocess.TimeoutExpired):
        service.start_experimental_agent(root, commit, run=fail)
    assert len(calls) == 1


def test_agent_launch_refuses_unverified_or_changed_generation(world, monkeypatch):
    root, _, _, run = world
    service, commit, _, _, _ = _agent_launch_fixture(root, monkeypatch)
    with pytest.raises(ValueError, match="not active"):
        service.start_experimental_agent(root, "b" * 40, run=run)
    monkeypatch.setattr(service.managed_startup, "_generation_launch", lambda *a, **k: None)
    with pytest.raises(ValueError, match="failed verification"):
        service.start_experimental_agent(root, commit, run=run)
    release = root / "releases" / commit
    python = root / ".venv" / "bin" / "python"
    def changed(*args, **kwargs):
        return python, release / "src/sc_core_daemon.py"
    # Use a separate mutable reference for the two reads.
    reads = iter([{"current": commit, "previous": None, "seq": 1, "runtime": {}},
                  {"current": commit, "previous": None, "seq": 2, "runtime": {}}])
    monkeypatch.setattr(service.ma, "read_active", lambda _: next(reads))
    monkeypatch.setattr(service.managed_startup, "_generation_launch", changed)
    with pytest.raises(ValueError, match="changed during verification"):
        service.start_experimental_agent(root, commit, run=run)

@pytest.mark.parametrize("lock_name", ["playback_runtime_lock", "bootstrap_runtime_lock"])
def test_agent_admission_refuses_runtime_replacement(world, monkeypatch, lock_name):
    import install_location
    import managed_retire

    root, _, calls, run = world
    service, commit, _, _, _ = _agent_launch_fixture(root, monkeypatch)
    with getattr(install_location, lock_name)(root):
        with pytest.raises(install_location.InstallBusy):
            service.start_experimental_agent(root, commit, run=run)
    assert not calls
    assert managed_retire.pinned_generations(root) == set()
    service.start_experimental_agent(root, commit, run=run)
    assert len(calls) == 1
    assert managed_retire.pinned_generations(root) == {commit}


def test_agent_generation_is_durably_pinned_before_manager_submission(world, monkeypatch):
    import managed_retire

    root, _, _, _ = world
    service, commit, _, _, _ = _agent_launch_fixture(root, monkeypatch)
    seen = []

    def ambiguous(command, **kwargs):
        seen.append(managed_retire.pinned_generations(root))
        raise subprocess.TimeoutExpired(command, 15)

    with pytest.raises(subprocess.TimeoutExpired):
        service.start_experimental_agent(root, commit, run=ambiguous)
    assert seen == [{commit}]
    # An unknown submission outcome never releases the protection.
    assert managed_retire.pinned_generations(root) == {commit}


@pytest.mark.parametrize("refusal", ["pin", "verification"])
def test_agent_launch_refusal_neither_submits_nor_pins(world, monkeypatch, refusal):
    import managed_retire

    root, _, calls, run = world
    service, commit, _, _, _ = _agent_launch_fixture(root, monkeypatch)
    if refusal == "pin":
        # Verification passes, then an activation is in flight at pin time.
        monkeypatch.setattr(service.ma, "pending_transaction", lambda _: {"state": "switched"})
        error, message = service.ma.ActivationError, "not settled active"
    else:
        monkeypatch.setattr(service.managed_startup, "_generation_launch", lambda *a, **k: None)
        error, message = ValueError, "failed verification"
    with pytest.raises(error, match=message):
        service.start_experimental_agent(root, commit, run=run)
    assert calls == []
    assert managed_retire.pinned_generations(root) == set()


def test_agent_launcher_verifies_real_staged_manifest_before_manager(world, tmp_path, monkeypatch):
    import hashlib
    import cast_agent_service as service
    import managed_generations as mg

    root, _, calls, run = world
    root.chmod(0o700)  # staging demands a private root; the fixture's mkdir follows the umask
    source = tmp_path / "candidate"
    source.mkdir()
    commit = "c" * 40
    entries = {}
    for name in ("src/cast_agent.py", "src/sc_core_daemon.py", ".venv/bin/python"):
        file = source / name
        file.parent.mkdir(parents=True, exist_ok=True)
        content = b"# fixture\n"
        file.write_bytes(content)
        entries[name] = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    release = mg.stage_local_snapshot(root, source, commit, entries)
    monkeypatch.setattr(service.ma, "read_active", lambda _: {
        "current": commit, "previous": None, "seq": 1, "runtime": None})
    monkeypatch.setattr(service.ma, "generation_shadowed", lambda _: False)
    monkeypatch.setattr(service.managed_startup.managed_probe, "default_probe", lambda *a, **kw: True)
    service.start_experimental_agent(root, commit, run=run)
    assert len(calls) == 1
    (release / "src/cast_agent.py").write_bytes(b"# tampered\n")
    with pytest.raises(ValueError, match="failed verification"):
        service.start_experimental_agent(root, commit, run=run)
    assert len(calls) == 1

def test_real_agent_launcher_pins_profile_target_and_independent_unit(world, monkeypatch):
    import cast_owner_auth
    import ipc_platform
    import paths

    root, _, calls, run = world
    service, commit, release, python, _ = _agent_launch_fixture(root, monkeypatch)
    target = "12345678-1234-4234-8234-123456789abc"
    stable = target.replace("-", "")
    monkeypatch.setattr(cast_owner_auth, "is_profile_core_owner", lambda *a: True)
    monkeypatch.setattr(ipc_platform, "default_endpoint_path",
                        lambda: Path("/tmp/sc-test/core.sock"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "profile"))
    monkeypatch.setenv("XDG_STATE_HOME", str(root / "state"))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    service.start_experimental_agent(root, commit, target=target,
                                     address="127.0.0.1:8009", run=run)
    command, = calls
    assert "--unit=smoothcast-cast-agent-" + stable + ".service" in command
    assert "--setenv=SMOOTHCAST_REAL_CAST_WORKER=1" in command
    assert "--setenv=XDG_CONFIG_HOME=" + str(root / "profile") in command
    assert "--property=UnsetEnvironment=XDG_RUNTIME_DIR" in command
    assert "--property=Restart=no" in command
    assert "--replace" not in command
    assert command[-8:] == [
        "--real-target", stable, "--real-address", "127.0.0.1:8009",
        "--socket", "/tmp/sc-test/agent-" + stable + ".sock",
        "--state-dir", str(paths.state_dir() / "cast-agent" / stable)]


def test_real_agent_launcher_refuses_non_owner_and_partial_request(world, monkeypatch):
    import cast_owner_auth

    root, _, calls, run = world
    service, commit, _, _, _ = _agent_launch_fixture(root, monkeypatch)
    target = "12345678123442348234123456789abc"
    monkeypatch.setattr(cast_owner_auth, "is_profile_core_owner", lambda *a: False)
    with pytest.raises(PermissionError, match="profile core ownership"):
        service.start_experimental_agent(root, commit, target=target,
                                         address="127.0.0.1:8009", run=run)
    with pytest.raises(ValueError, match="target and address together"):
        service.start_experimental_agent(root, commit, target=target, run=run)
    assert calls == []


def test_registration_refuses_active_bootstrap_without_mutating_service(world):
    root, config, calls, run = world
    with install_location.bootstrap_runtime_lock(root):
        with pytest.raises(install_location.InstallBusy):
            boot_service.enable(root, config=config, run=run)
        assert not install_location.boot_service_registered(root)
        assert not boot_service.unit_path(config).exists()
        assert all(command[0] == "loginctl" for command in calls)
    # Failed nested acquisition releases both registration locks.
    boot_service.enable(root, config=config, python="/usr/bin/python3", run=run)
    assert install_location.boot_service_registered(root)


def test_registration_holds_provisioning_until_marker_and_unit_are_published(world, monkeypatch):
    root, config, _, run = world
    original = boot_service._write_unit
    seen = []

    def write(path, content):
        assert install_location.boot_service_registered(root)
        with pytest.raises(install_location.InstallBusy):
            with install_location.bootstrap_runtime_lock(root):
                pytest.fail("bootstrap entered registration transaction")
        seen.append(path)
        original(path, content)

    monkeypatch.setattr(boot_service, "_write_unit", write)

    def manager(command, **kwargs):
        if command[0] == "systemctl":
            with install_location.bootstrap_runtime_lock(root):
                with pytest.raises(install_location.InstallBusy, match="boot service"):
                    install_location._refuse_service_maintenance(root)
        return run(command, **kwargs)

    boot_service.enable(root, config=config, python="/usr/bin/python3", run=manager)
    assert seen == [boot_service.unit_path(config)]


@pytest.fixture
def after_start(world, monkeypatch, tmp_path):
    """Run the service once; ``claim(at)`` is what the daemon left behind when it exited."""
    import auto_update
    root, config, _, run = world
    boot_service.enable(root, config=config, run=run)
    for key in ("SMOOTHCAST_LAUNCH", "SMOOTHCAST_NO_BROWSER", "SMOOTHCAST_BOOT_FOREGROUND"):
        monkeypatch.setenv(key, "")
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(auto_update, "service_stage_root", lambda: stage)

    def go(text, status=75):
        def start(_args):
            if text is not None:
                (stage / "service-bounce.json").write_text(text, encoding="utf-8")
            return status
        return boot_service.run_service(root, start=start)
    return go


def _claim(offset=0, commit="a" * 40):
    import json
    import time
    return json.dumps({"commit": commit, "at": int(time.time()) + offset, "pid": 1})


def test_a_planned_update_restart_is_named_and_not_reported_as_a_failure(after_start, capsys):
    # #10731: systemd called every planned update restart a failure of the service.
    status = after_start(_claim())
    assert status == 76
    assert "restarting for update aaaaaaaaaaaa" in capsys.readouterr().err
    lines = boot_service.unit_text(ROOT, "/usr/bin/python3").splitlines()
    assert f"SuccessExitStatus={status}" in lines and f"RestartForceExitStatus={status}" in lines
    assert "Restart=on-failure" in lines and "RestartPreventExitStatus=3" in lines


# The claim is made inside the test: the time in a test's name would differ between pytest workers.
@pytest.mark.parametrize("text, claim", [
    (None, None), ("{broken", None), ("[]", None), ("{}", None),
    (None, {"offset": -3600}), (None, {"offset": 3600}), (None, {"commit": "../x"}),
    ('{"commit": "%s", "at": "now"}' % ("a" * 40), None),
], ids=["none", "broken", "list", "empty", "before this start", "in the future", "bad commit", "bad time"])
def test_an_exit_no_update_explains_stays_a_failure(after_start, capsys, text, claim):
    assert after_start(_claim(**claim) if claim else text) == 75
    assert "restarting for update" not in capsys.readouterr().err


@pytest.mark.parametrize("status", [0, 1, 3])
def test_a_claim_never_changes_another_exit_status(after_start, status):
    assert after_start(_claim(), status) == status
