"""A failed or killed first start of the boot service never keeps the next start down (#10165).

Real activation journal, lease, lifetime locks and launch path on a temporary install; only the
daemon process, its endpoint and the candidate's network/health inputs are fakes.
"""
from __future__ import annotations

import json
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

SETUP = Path(__file__).resolve().parents[1] / "setup"
sys.path.insert(0, str(SETUP))
sys.path.insert(0, str(SETUP.parent / "src"))
import auto_update
import boot_service
import daemon_launch
import install_location
import launch
import managed_activation as ma
import managed_probe
import managed_startup as ms
from test_managed_startup import A, B, ok, stage

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user service")


class Killed(BaseException):
    """The supervisor dies here: no handler of the product code may run."""


class Child:
    """A daemon child. ``mode``: serves, hangs (ignores SIGTERM), immortal or killed."""

    pid = 4_000_000

    def __init__(self, mode):
        self.mode, self.killed, self.reaped = mode, False, False

    def poll(self):
        # As the kernel behaves on a loaded host: SIGKILL is sent, the exit is seen only later.
        return -9 if self.reaped else None

    def terminate(self):
        pass

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        if self.mode == "serves":
            self.reaped = True
            return 0
        if self.killed and self.mode != "immortal":
            self.reaped = True
            return -9
        raise subprocess.TimeoutExpired("daemon", timeout)


class World:
    def __init__(self, root):
        self.root, self.mode = root, "serves"
        self.served, self.children, self.primaries = [], [], []
        self.core = False

    def popen(self, command, *, env, **_kw):
        if self.mode == "killed":
            raise Killed
        child = Child(self.mode)
        self.children.append(child)
        commit = Path(command[1]).parents[1].name
        if self.mode == "serves":
            self.served.append(commit)
            if env.get(ms.READY_ENV):
                Path(env[ms.READY_ENV]).write_text(commit)
        return child

    def start(self, mode="serves"):
        """One service start in a fresh process: no memory of an earlier adoption."""
        self.mode = mode
        ms._adopted = None
        return boot_service.run_service(self.root)

    def journal(self):
        return ma._load_journal(self.root)["state"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "install"
    root.mkdir(mode=0o700)
    for commit in (A, B):
        stage(root, commit, tmp_path, {
            "src/cast_control.py": b"# app\n", "src/sc_core_daemon.py": b"# daemon\n",
            ".venv/bin/python": b"#!/bin/sh\n"})
    runtime = root / ".venv" / "bin" / "python"
    runtime.parent.mkdir(parents=True)
    runtime.write_bytes(b"#!/bin/sh\n")
    ma.acknowledge(root, ma.activate(root, A, probe=ok, runtime=runtime), A)
    (root / install_location.BOOT_SERVICE_MARKER).write_bytes(boot_service.MARKER)

    # run_service exports these for good; left set, a later test's launch opens no browser (#10477).
    for name in ("SMOOTHCAST_LAUNCH", "SMOOTHCAST_NO_BROWSER", "SMOOTHCAST_BOOT_FOREGROUND"):
        monkeypatch.setenv(name, "")  # delenv alone records no undo for an absent key
        monkeypatch.delenv(name)
    w = World(root)
    monkeypatch.setattr(ms, "_adopted", None)
    monkeypatch.setattr(boot_service, "validate_root", lambda _root: None)
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.setattr(launch, "gui_instances", lambda **_kw: list(w.primaries))
    monkeypatch.setattr(launch, "runtime_environment", dict)

    def main(args):  # launch.main refuses under the test context; keep its error contract
        try:
            return launch.launch_daemon(args)
        except (OSError, RuntimeError) as exc:
            print(f"SmoothCast could not start: {exc}", file=sys.stderr)
            return 1
    monkeypatch.setattr(launch, "main", main)
    monkeypatch.setattr(managed_probe, "default_probe", ok)
    monkeypatch.setattr(managed_probe, "install_runtime", lambda _root: runtime)
    for name, value in {
            "setting_enabled": lambda _root: True,
            "service_stage_root": lambda: tmp_path / "stages",
            "_stage_state": lambda _root: {"commit": B},
            "selected_revision": lambda r: ma.read_active(r)["current"],
            "latest_tip": lambda: B,
            "validate_staged": lambda *_a: True,
            "health_probe": ok}.items():
        monkeypatch.setattr(auto_update, name, value)
    monkeypatch.setattr(daemon_launch, "core_running", lambda: w.core)
    monkeypatch.setattr(daemon_launch, "launch_environment", lambda env, **_kw: dict(env))
    monkeypatch.setattr(daemon_launch, "wait_endpoint", lambda **_kw: (
        {"pid": Child.pid, "url": "http://127.0.0.1:50001/"} if w.mode == "serves" else None))
    monkeypatch.setattr(subprocess, "Popen", w.popen)
    return w


def test_healthy_first_start_activates_the_candidate(world):
    world.start()
    assert world.served == [B] and world.journal() == "acked"
    assert not (world.root / ma.LEASE).exists()


def test_slow_first_start_then_immediate_restart_serves_the_previous_build(world, capsys):
    assert world.start("hangs") == 1
    assert "did not start serving" in capsys.readouterr().err
    assert world.children[0].reaped  # rollback only after our own child is confirmed gone
    assert world.journal() == "rolled_back"
    assert not (world.root / ma.LEASE).exists()

    world.start()
    assert world.served == [A]
    assert ma.read_active(world.root)["current"] == A
    # The same build is not retried at every start, or it could keep the service down.
    assert auto_update.automatic_retry_blocked(world.root, B)


def test_child_that_outlives_the_kill_is_never_rolled_back_under(world, capsys):
    assert world.start("immortal") == 1
    assert "exit is not confirmed" in capsys.readouterr().err
    assert world.journal() == "awaiting_launch"
    assert ma.read_active(world.root)["current"] == B

    world.primaries = [Child.pid]  # still there at the next start: nothing may be switched
    assert world.start() == 1
    assert world.served == [] and world.journal() == "awaiting_launch"

    world.primaries = []
    world.start()
    assert world.served == [A] and world.journal() == "rolled_back"


def test_another_core_owner_keeps_the_dead_start_untouched(world):
    with pytest.raises(Killed):
        world.start("killed")
    world.core = True
    assert world.start() == 0  # attached to the core that already serves
    assert world.children == [] and world.served == []
    assert world.journal() == "awaiting_launch" and (world.root / ma.LEASE).exists()


def test_supervisor_killed_before_cleanup_then_restart_serves(world):
    with pytest.raises(Killed):
        world.start("killed")
    lease = json.loads((world.root / ma.LEASE).read_text())
    assert world.journal() == "awaiting_launch" and lease["expires"] > time.time() + 200

    world.start()
    assert world.served == [A] and world.journal() == "rolled_back"
    assert not (world.root / ma.LEASE).exists()


@pytest.mark.parametrize("step", [
    "activation.lease", "state:planned", "before_switch", "after_switch", "state:switched"])
def test_supervisor_killed_during_the_switch_then_restart_serves(world, monkeypatch, step):
    real = ma.activate

    def activate(*args, **kwargs):
        def hook(name):
            if name == step:
                raise Killed
        if step == "activation.lease":  # lease taken, journal not yet written
            monkeypatch.setattr(ma, "_save", lambda *_a: (_ for _ in ()).throw(Killed()))
        return real(*args, hook=hook, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(ma, "activate", activate)
        save = ma._save
        with pytest.raises(Killed):
            world.start()
        monkeypatch.setattr(ma, "_save", save)
    assert (world.root / ma.LEASE).exists()
    monkeypatch.setattr(auto_update, "setting_enabled", lambda _root: False)
    world.start()
    assert world.served == [A]
    assert not (world.root / ma.LEASE).exists()


def test_lease_of_a_live_manual_launcher_is_never_taken(world):
    """A manual launch holds no lifetime lock, so its lease carries no proof and must expire."""
    txn = ma.activate(world.root, B, probe=ok, runtime=world.root / ".venv/bin/python")
    ma.defer_for_launch(world.root, txn, B)
    assert ms.adopt_pending(world.root, txn, B)
    before = (world.root / ma.LEASE).read_bytes()

    assert world.start() == 1  # refused, exactly as before
    assert world.served == [] and (world.root / ma.LEASE).read_bytes() == before
    assert ma.acknowledge(world.root, txn, B) == "acked"  # the live owner still finishes


def test_reclaim_requires_the_lifetime_locks(world):
    with pytest.raises(Killed):
        world.start("killed")
    before = (world.root / ma.LEASE).read_bytes()
    with pytest.raises(ma.ActivationError, match="lifetime locks"):
        ma.reclaim_service_lease(world.root)
    with pytest.raises(ma.ActivationError, match="Another activation"):
        ma.activate(world.root, A, probe=ok)
    assert (world.root / ma.LEASE).read_bytes() == before


_SUPERVISOR = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import install_location, managed_activation as ma
root = Path(sys.argv[2])
with install_location.boot_service_lock(root):
    txn = ma.activate(root, sys.argv[3], probe=lambda _r: True)
    ma.defer_for_launch(root, txn, sys.argv[3])
    ma.adopt_for_launch(root, txn, sys.argv[3])
    print("adopted", flush=True)
    time.sleep(120)
"""


def test_a_live_supervisor_excludes_others_until_the_kernel_drops_its_locks(tmp_path):
    root = tmp_path / "install"
    root.mkdir(mode=0o700)
    for commit in (A, B):
        stage(root, commit, tmp_path, {"src/app.py": b"# app\n"})
    ma.acknowledge(root, ma.activate(root, A, probe=ok), A)
    process = subprocess.Popen([sys.executable, "-c", _SUPERVISOR, str(SETUP), str(root), B],
                               stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "adopted"
        with pytest.raises(install_location.InstallBusy):
            with install_location.boot_service_lock(root):
                pytest.fail("two supervisors own one installation")
        with pytest.raises(ma.ActivationError):
            ma.reclaim_service_lease(root)
        assert ma.recover(root) == "busy"
        process.send_signal(signal.SIGKILL)
        process.wait(30)
    finally:
        process.kill()
        process.wait(30)
        process.stdout.close()
    with install_location.boot_service_lock(root):
        assert ma.reclaim_service_lease(root) == "rolled_back"
        assert ma.reclaim_service_lease(root) == "idle"  # idempotent
    assert ma.read_active(root)["current"] == A
    assert not (root / ma.LEASE).exists()


def test_crash_inside_the_reclaim_is_replayed(world):
    with pytest.raises(Killed):
        world.start("killed")

    def hook(name):
        if name == f"{ma.ACTIVE}:replaced":
            raise Killed
    with install_location.boot_service_lock(world.root):
        with pytest.raises(Killed):
            ma.reclaim_service_lease(world.root, hook=hook)
    assert world.journal() == "awaiting_launch"
    world.start()
    assert world.served == [A] and not (world.root / ma.LEASE).exists()
