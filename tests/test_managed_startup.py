"""Launch-time activation wiring: settle, honour the generation, ack (#581)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import managed_activation as ma
import managed_generations as mg
import managed_startup as ms
import version

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="No race-safe staging primitive")

A, B = "a" * 40, "b" * 40


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def stage(root, commit, tmp_path, files):
    source = tmp_path / f"src-{commit[:2]}"
    source.mkdir(exist_ok=True)
    manifest = {}
    for name, data in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        manifest[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    mg.stage_local_snapshot(root, source, commit, manifest)


def launcher_files(commit):
    return {"src/cast_control.py": f"# {commit[:4]}\n".encode(),
            ".venv/bin/python": b"#!/bin/sh\n"}


def ok(_path, **_kwargs):
    return True


@pytest.fixture
def root(tmp_path):
    install = tmp_path / "install"
    install.mkdir(mode=0o700)
    stage(install, A, tmp_path, launcher_files(A))
    stage(install, B, tmp_path, launcher_files(B))
    return install


def activate_a(root, clock):
    txn = ma.activate(root, A, probe=ok, clock=clock)
    ma.acknowledge(root, txn, A, clock=clock)


def test_flat_install_has_no_activation_and_settles_idle(tmp_path):
    flat = tmp_path / "flat"
    flat.mkdir()
    assert ms.activated(flat) is False
    assert ms.settle(flat) == "idle"
    assert ms.pending(flat) is None
    assert ms.active_launch(flat) is None


def test_active_launch_honours_verified_generation(root, monkeypatch):
    clock = Clock()
    activate_a(root, clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    target = ms.active_launch(root)
    assert target == (root / "releases" / A / ".venv" / "bin" / "python",
                      root / "releases" / A / "src" / "cast_control.py")


def test_active_launch_falls_back_when_probe_rejects(root, monkeypatch):
    clock = Clock()
    activate_a(root, clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", lambda _path, **_kwargs: False)
    assert ms.active_launch(root) is None


def test_active_launch_falls_back_when_release_is_dirty(root, monkeypatch):
    clock = Clock()
    activate_a(root, clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    (root / "releases" / A / "src" / "cast_control.py").write_bytes(b"# tampered\n")
    assert ms.active_launch(root) is None


def test_active_launch_prunes_bytecode_an_earlier_launch_wrote_back(root, monkeypatch):
    """A launched generation is compiled, not dirty (#1878).

    A launcher whose verification predates bytecode tolerance reads the
    ``__pycache__`` an earlier launch left behind as unexpected files and refuses
    the generation, so the installation boots the flat checkout forever. Pruning
    that derived bytecode restores the staged identity and the generation runs.
    """
    clock = Clock()
    activate_a(root, clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    cache = root / "releases" / A / "setup" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "auto_update.cpython-313.pyc").write_bytes(b"\x00compiled")
    monkeypatch.setattr(ma, "_is_bytecode_cache", lambda _relative: False)
    assert ms.active_launch(root) == (root / "releases" / A / ".venv" / "bin" / "python",
                                      root / "releases" / A / "src" / "cast_control.py")
    assert not cache.exists()


def test_active_launch_still_refuses_a_real_modification_after_pruning(root, monkeypatch):
    clock = Clock()
    activate_a(root, clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    cache = root / "releases" / A / "setup" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "auto_update.cpython-313.pyc").write_bytes(b"\x00compiled")
    (root / "releases" / A / "src" / "cast_control.py").write_bytes(b"# tampered\n")
    monkeypatch.setattr(ma, "_is_bytecode_cache", lambda _relative: False)
    assert ms.active_launch(root) is None
    assert not cache.exists()          # derived bytes still cleared, the edit refused


def test_prune_derived_bytecode_keeps_every_source_file(root):
    release = root / "releases" / A
    cache = release / "src" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "cast_control.cpython-313.pyc").write_bytes(b"a")
    (cache / "keep.txt").write_bytes(b"b")
    assert ms.prune_derived_bytecode(release) is True
    assert not (cache / "cast_control.cpython-313.pyc").exists()
    assert (cache / "keep.txt").read_bytes() == b"b"      # not bytecode, preserved
    assert (release / "src" / "cast_control.py").is_file()
    assert ms.prune_derived_bytecode(release) is False    # nothing left to prune


def test_active_launch_boots_the_generation_it_replaced(root, monkeypatch):
    """Graceful degradation: run the newest usable build, never the stale flat."""
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.acknowledge(root, txn, B, clock=clock)
    assert ma.read_active(root) == {"current": B, "previous": A, "seq": 2, "runtime": None}
    monkeypatch.setattr(ms.managed_probe, "default_probe",
                        lambda path, **_kwargs: Path(path).name != B)
    assert ms.active_launch(root) == (root / "releases" / A / ".venv" / "bin" / "python",
                                      root / "releases" / A / "src" / "cast_control.py")


def test_pending_tracks_switched_then_clears_on_ack(root):
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    assert ms.pending(root) == (txn, B)
    ma.acknowledge(root, txn, B, clock=clock)
    assert ms.pending(root) is None


def test_idle_pending_is_adopted_by_next_primary(root):
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    clock.now += 10_000
    assert ms.settle(root) == "awaiting_launch"
    assert ms.pending(root) == (txn, B)
    assert ms.adopt_pending(root, txn, B) is True
    ma.acknowledge(root, txn, B, clock=clock)
    assert ms.pending(root) is None


def test_launcher_adopts_and_probes_idle_generation_before_start(root, monkeypatch):
    import launch
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok)
    ma.defer_for_launch(root, txn, B)
    clock.now += 10_000
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    target = launch.managed_target()
    assert target == (root / "releases" / B / ".venv" / "bin" / "python",
                      root / "releases" / B / "src" / "cast_control.py")
    assert ma._validated_lease(root)["txn"] == txn
    assert ma._load_journal(root)["state"] == "awaiting_launch"


def test_launcher_honours_live_switch_lease_without_re_adopting(root, monkeypatch):
    import launch
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok)
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    assert launch.managed_target() == (
        root / "releases" / B / ".venv" / "bin" / "python",
        root / "releases" / B / "src" / "cast_control.py",
    )
    assert ma._load_journal(root)["state"] == "switched"
    assert ma._validated_lease(root)["txn"] == txn


def test_launcher_rolls_back_idle_generation_when_launch_probe_fails(root, monkeypatch):
    import launch
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    clock.now += 10_000
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(ms.managed_probe, "default_probe", lambda *_a, **_k: False)
    assert launch.managed_target() is None
    assert ma.read_active(root)["current"] == A
    assert ma._load_journal(root)["state"] == "rolled_back"


def test_launcher_process_acknowledges_only_the_ready_commit(root, monkeypatch):
    import launch
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    ma.adopt_for_launch(root, txn, B)

    class Process:
        def wait(self):
            return 0

    original_cwd = Path.cwd()
    def popen(_command, *, cwd, env):
        assert Path(cwd) == root
        Path(env[ms.READY_ENV]).write_text(B)
        return Process()

    monkeypatch.setattr(launch.subprocess, "Popen", popen)
    try:
        assert launch.run_managed(root, ["python", "app.py"], {}) == 0
    finally:
        os.chdir(original_cwd)
    assert ma._load_journal(root)["state"] == "acked"
    assert ma.read_active(root)["current"] == B


def test_launcher_start_failure_rolls_back_deferred_generation(root, monkeypatch):
    import launch
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    ma.adopt_for_launch(root, txn, B)
    original_cwd = Path.cwd()
    monkeypatch.setattr(launch.subprocess, "Popen",
                        lambda *_a, **_k: (_ for _ in ()).throw(OSError("not launchable")))
    try:
        with pytest.raises(OSError, match="not launchable"):
            launch.run_managed(root, ["python", "app.py"], {})
    finally:
        os.chdir(original_cwd)
    assert ma._load_journal(root)["state"] == "rolled_back"
    assert ma.read_active(root)["current"] == A


def test_settle_rolls_back_a_crashed_switch(root):
    clock = Clock()
    activate_a(root, clock)
    ma.activate(root, B, probe=ok, clock=clock)  # switched, never acknowledged
    clock.now += 10_000  # the lease has expired
    assert ms.settle(root) == "rolled_back"
    assert ma.read_active(root)["current"] == A


def test_read_ready_requires_an_exact_regular_file(tmp_path):
    path = tmp_path / "ready"
    assert ms.read_ready(path) is None
    path.write_text(B.upper())
    assert ms.read_ready(path) == B
    path.write_text("not-a-commit")
    assert ms.read_ready(path) is None


def test_await_acknowledgement_confirms_the_published_commit(root, tmp_path):
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ready = tmp_path / "ready"
    ready.write_text(B)
    assert ms.await_acknowledgement(root, txn, B, ready, clock=clock) is True
    assert ma.read_active(root)["current"] == B


def test_await_acknowledgement_times_out_without_a_commit(root, tmp_path):
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    advance = lambda seconds: setattr(clock, "now", clock.now + seconds)  # noqa: E731
    assert ms.await_acknowledgement(
        root, txn, B, tmp_path / "ready", timeout=1.0, clock=clock, sleep=advance) is False
    assert ma.read_active(root)["current"] == B  # still awaiting, not rolled back


def test_staged_generation_reports_its_own_commit(root):
    # The primary proves the commit it loaded from the generation it runs.
    assert version.read_checkout_revision(root / "releases" / A) == A


def source_only(commit):
    return {"src/cast_control.py": f"# {commit[:4]}\n".encode()}


@pytest.fixture
def shared_root(tmp_path):
    """An install whose generations carry no per-release venv."""
    install = tmp_path / "shared-install"
    install.mkdir(mode=0o700)
    stage(install, A, tmp_path, source_only(A))
    stage(install, B, tmp_path, source_only(B))
    return install


def runtime_path(root):
    return root / ".venv" / "bin" / "python"


def install_runtime(root):
    path = runtime_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"#!/bin/sh\nexit 0\n")
    return path


def test_active_launch_uses_the_recorded_shared_runtime(shared_root, monkeypatch):
    clock = Clock()
    runtime = install_runtime(shared_root)
    txn = ma.activate(shared_root, A, probe=ok, runtime=runtime, clock=clock)
    ma.acknowledge(shared_root, txn, A, clock=clock)
    seen = []

    def probe(_release, **kwargs):
        seen.append(kwargs)
        return True

    monkeypatch.setattr(ms.managed_probe, "default_probe", probe)
    assert ms.active_launch(shared_root) == (
        runtime, shared_root / "releases" / A / "src" / "cast_control.py")
    assert seen == [{"fallback_python": runtime}]  # probed with exactly that interpreter


def test_active_launch_refuses_a_moved_or_replaced_shared_runtime(shared_root, monkeypatch):
    clock = Clock()
    runtime = install_runtime(shared_root)
    txn = ma.activate(shared_root, A, probe=ok, runtime=runtime, clock=clock)
    ma.acknowledge(shared_root, txn, A, clock=clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    runtime.unlink()
    assert ms.active_launch(shared_root) is None
    runtime.write_bytes(b"#!/bin/sh\n# a different runtime\n")
    assert ms.active_launch(shared_root) is None


def test_release_venv_still_wins_over_the_recorded_shared_runtime(root, monkeypatch):
    clock = Clock()
    runtime = install_runtime(root)
    txn = ma.activate(root, A, probe=ok, runtime=runtime, clock=clock)
    ma.acknowledge(root, txn, A, clock=clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    assert ms.active_launch(root) == (root / "releases" / A / ".venv" / "bin" / "python",
                                      root / "releases" / A / "src" / "cast_control.py")


def test_activation_without_a_recorded_runtime_stays_flat(shared_root, monkeypatch):
    clock = Clock()
    txn = ma.activate(shared_root, A, probe=ok, clock=clock)
    ma.acknowledge(shared_root, txn, A, clock=clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    assert ms.active_launch(shared_root) is None  # never falls back to a guessed runtime


def test_runtime_probe_then_launch_reuses_own_pending_lease(root, monkeypatch):
    import launch

    activate_a(root, Clock())
    txn = ma.activate(root, B, probe=ok)
    ma.defer_for_launch(root, txn, B)
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    monkeypatch.setattr(ms, "_adopted", None)
    assert launch.runtime_ready()
    lease = ma._validated_lease(root)
    assert lease["txn"] == txn
    # sc.py calls runtime_ready before launch.main selects the same generation.
    assert launch.managed_target() == (
        root / "releases" / B / ".venv" / "bin" / "python",
        root / "releases" / B / "src" / "cast_control.py",
    )
    assert ma._validated_lease(root) == lease  # no renewal
    ma.acknowledge(root, txn, B)
    assert ma.read_active(root)["current"] == B


def test_adoption_does_not_reuse_another_launchers_lease(root, monkeypatch):
    activate_a(root, Clock())
    txn = ma.activate(root, B, probe=ok)
    ma.defer_for_launch(root, txn, B)
    monkeypatch.setattr(ms, "_adopted", None)
    assert ms.adopt_pending(root, txn, B)
    lease = ma._validated_lease(root)
    # Simulate a different process (also covers inherited state after fork).
    pid = os.getpid()
    monkeypatch.setattr(ms.os, "getpid", lambda: pid + 1)
    with pytest.raises(ma.ActivationError, match="Another activation"):
        ms.adopt_pending(root, txn, B)
    assert ma._validated_lease(root) == lease


def test_confirmed_acknowledgement_starts_background_retirement(root, tmp_path, monkeypatch):
    import managed_retire
    calls = []
    monkeypatch.setattr(managed_retire, "retire_generations", lambda r: calls.append(r))
    monkeypatch.setattr(ms.threading, "Thread", lambda target, **kw: type("T", (), {"start": staticmethod(target)})())
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ready = tmp_path / "ready"
    ready.write_text(B)
    assert ms.await_acknowledgement(root, txn, B, ready, clock=clock) is True
    assert calls == [root]


def test_timed_out_acknowledgement_never_retires(root, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ms, "retire_in_background", lambda r: calls.append(r))
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    assert ms.await_acknowledgement(root, txn, B, tmp_path / "none", timeout=0, clock=clock,
                                    sleep=lambda s: None) is False
    assert calls == []


def test_daemon_only_generation_is_selected_without_native_entry(tmp_path, monkeypatch):
    install = tmp_path / "daemon-install"
    install.mkdir(mode=0o700)
    stage(install, A, tmp_path, {"src/sc_core_daemon.py": b"# headless\n",
                                ".venv/bin/python": b"#!/bin/sh\n"})
    activate_a(install, Clock())
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    assert ms.active_launch(install) is None
    assert ms.active_launch(install, entry=ms.managed_probe.DAEMON_ENTRY) == (
        install / "releases" / A / ".venv/bin/python",
        install / "releases" / A / "src/sc_core_daemon.py")


def test_daemon_selection_falls_back_to_verified_previous_daemon(tmp_path, monkeypatch):
    install = tmp_path / "daemon-install"
    install.mkdir(mode=0o700)
    stage(install, A, tmp_path, {"src/sc_core_daemon.py": b"# previous\n",
                                ".venv/bin/python": b"#!/bin/sh\n"})
    stage(install, B, tmp_path, launcher_files(B))
    clock = Clock()
    activate_a(install, clock)
    txn = ma.activate(install, B, probe=ok, clock=clock)
    ma.acknowledge(install, txn, B, clock=clock)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    assert ms.active_launch(install, entry=ms.managed_probe.DAEMON_ENTRY)[1] == (
        install / "releases" / A / "src/sc_core_daemon.py")
    (install / "releases" / A / "src/sc_core_daemon.py").write_bytes(b"tampered")
    assert ms.active_launch(install, entry=ms.managed_probe.DAEMON_ENTRY) is None


def test_failed_launch_can_rollback_only_its_unchanged_adopted_lease(root, monkeypatch):
    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    monkeypatch.setattr(ms, "_adopted", None)
    assert not ms.rollback_adopted(root, txn, B)
    assert ms.adopt_pending(root, txn, B)
    original = ma._validated_lease(root)
    with monkeypatch.context() as patch:
        patch.setattr(ma, "_validated_lease", lambda _: {**original, "expires": original["expires"] + 1})
        assert not ms.rollback_adopted(root, txn, B)
    with monkeypatch.context() as patch:
        patch.setattr(ms.time, "time", lambda: original["expires"] + 1)
        assert not ms.rollback_adopted(root, txn, B)
    assert not ms.rollback_adopted(root, txn, A)
    assert ma.read_active(root)["current"] == B
    assert ms.rollback_adopted(root, txn, B)
    assert ma.read_active(root)["current"] == A
    assert ms.pending(root) is None
    assert not ms.rollback_adopted(root, txn, B)


def _prespawn_launch(root, monkeypatch, *, core_running):
    """launch_daemon where the candidate B fails verification and A is the fallback."""
    import daemon_launch
    import launch

    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    monkeypatch.setattr(ms, "_adopted", None)
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(ms, "active_launch", lambda *_a, **_k: (
        root / "py", root / "releases" / A / "src" / "sc_core_daemon.py"))
    monkeypatch.setattr(daemon_launch, "core_running", lambda: core_running)

    def forbidden(*_a, **_k):
        raise AssertionError("pre-spawn rollback must not signal or spawn any process")

    for name in ("kill", "killpg"):
        monkeypatch.setattr(os, name, forbidden, raising=False)
    monkeypatch.setattr(launch.subprocess, "Popen", forbidden)
    monkeypatch.setattr(launch.daemon_default, "run", forbidden)
    with pytest.raises(RuntimeError, match="no verified matching daemon"):
        launch.launch_daemon(["--boot"])
    return txn


def test_prespawn_verification_failure_rolls_back_candidate_without_signals(root, monkeypatch):
    _prespawn_launch(root, monkeypatch, core_running=False)
    assert ma.read_active(root)["current"] == A
    assert ms.pending(root) is None  # the next launch is not wedged on the journal


def test_prespawn_verification_failure_leaves_a_running_daemon_and_journal_alone(root, monkeypatch):
    txn = _prespawn_launch(root, monkeypatch, core_running=True)
    assert ma.read_active(root)["current"] == B
    assert ms.pending(root) == (txn, B)


def test_prespawn_rollback_ignores_a_lease_adopted_by_another_launcher(root, monkeypatch):
    import launch

    clock = Clock()
    activate_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.defer_for_launch(root, txn, B)
    monkeypatch.setattr(ms, "_adopted", None)
    ms.adopt_pending(root, txn, B)
    monkeypatch.setattr(ms, "_adopted", None)  # as if another process holds this lease
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(ms, "active_launch", lambda *_a, **_k: None)
    import daemon_launch
    monkeypatch.setattr(daemon_launch, "core_running", lambda: False)
    with pytest.raises(RuntimeError, match="no verified matching daemon"):
        launch.launch_daemon(["--boot"])
    assert ma.read_active(root)["current"] == B and ms.pending(root) == (txn, B)
