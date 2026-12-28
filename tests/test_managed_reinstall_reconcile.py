"""A manual reinstall must not be shadowed by an older managed generation (#3106)."""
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
import paths  # noqa: F401  (real modules cached before the fake root is on sys.path)
import version  # noqa: F401

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="No race-safe staging primitive")

A, B = "a" * 40, "b" * 40


class Clock:
    now = 1_000.0

    def __call__(self):
        return self.now


def stage(root, commit, tmp_path):
    source = tmp_path / f"src-{commit[:2]}"
    source.mkdir(exist_ok=True)
    files = {"src/cast_control.py": f"# {commit[:4]}\n".encode(),
             "src/version.py": b"MAJOR = 2\nMINOR = 5\nPATCH = 260\n",
             ".venv/bin/python": b"#!/bin/sh\n"}
    manifest = {}
    for name, data in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        manifest[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    mg.stage_local_snapshot(root, source, commit, manifest)


def ok(_path, **_kwargs):
    return True


@pytest.fixture
def root(tmp_path, monkeypatch):
    install = tmp_path / "install"
    install.mkdir(mode=0o700)
    stage(install, A, tmp_path)
    stage(install, B, tmp_path)
    monkeypatch.setattr(ms.managed_probe, "default_probe", ok)
    return install


def activated_a(root, clock):
    txn = ma.activate(root, A, probe=ok, clock=clock)
    ma.acknowledge(root, txn, A, clock=clock)


def test_reinstall_after_generation_retires_reference(root):
    clock = Clock()
    activated_a(root, clock)
    assert ms.active_launch(root) is not None
    assert ma.reconcile_install(root, clock=clock) == "retired"
    assert ma.read_active(root)["current"] is None
    assert ms.active_launch(root) is None            # flat install runs
    assert (root / "releases" / A).is_dir()          # nothing deleted
    assert ma.activation_outcome(root)[0] == "aborted"  # known terminal state
    assert ma.recover(root, clock=clock) == "aborted"  # terminal, idempotent
    assert not (root / ma.LEASE).exists()


def test_retire_settles_open_transaction_first(root):
    clock = Clock()
    activated_a(root, clock)
    ma.activate(root, B, probe=ok, clock=clock)       # switched, never acked
    clock.now += ma.DEFAULT_ACK_SECONDS + 1           # its lease expired
    assert ma.reconcile_install(root, clock=clock) == "retired"
    active = ma.read_active(root)
    assert active["current"] is None and active["previous"] is None
    assert ma.pending_transaction(root) is None


def test_live_lease_is_never_stolen_marker_guards_instead(root, capsys):
    clock = Clock()
    activated_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)  # holds live lease
    assert ma.reconcile_install(root, clock=clock) == "busy"
    assert ma.read_active(root)["current"] == B        # untouched
    assert ma.pending_transaction(root)["txn"] == txn
    assert ma.generation_shadowed(root) is True
    assert ms.active_launch(root) is None
    assert capsys.readouterr().err.count("\n") == 1    # one civil line


def test_no_generation_installs_no_marker(root, tmp_path):
    flat = tmp_path / "flat"
    flat.mkdir()
    assert ma.reconcile_install(flat) == "flat"
    assert not (flat / ma.MARKER).exists()
    assert ma.generation_shadowed(flat) is False
    assert ms.active_launch(flat) is None


def test_marker_absent_keeps_legacy_preference(root):
    activated_a(root, Clock())
    assert not (root / ma.MARKER).exists()
    assert ma.generation_shadowed(root) is False
    assert ms.active_launch(root) is not None


def test_activation_after_install_wins_again(root):
    clock = Clock()
    activated_a(root, clock)
    assert ma.reconcile_install(root, clock=clock) == "retired"
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.acknowledge(root, txn, B, clock=clock)
    assert ma.generation_shadowed(root) is False
    target = ms.active_launch(root)
    assert target is not None and B in str(target[1])


def test_corrupt_marker_does_not_shadow_or_crash(root):
    activated_a(root, Clock())
    (root / ma.MARKER).write_text("not json")
    assert ma.generation_shadowed(root) is False
    assert ms.active_launch(root) is not None


def test_version_query_agrees_with_running_tree(root, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "sc_under_test", Path(__file__).resolve().parents[1] / "sc.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    import launch
    monkeypatch.setattr(launch, "gui_instances", lambda **_k: [])
    (root / "src").mkdir()
    (root / "src" / "version.py").write_text("MAJOR = 2\nMINOR = 5\nPATCH = 742\n")
    clock = Clock()
    activated_a(root, clock)
    assert sc._installed_version(root) == "2.5.260"   # legacy: generation runs
    ma.write_install_marker(root)                     # reinstall, retire skipped
    assert sc._installed_version(root) == "2.5.742"
    ma.reconcile_install(root, clock=clock)
    assert sc._installed_version(root) == "2.5.742"


def test_rollback_of_inflight_switch_does_not_unshadow_older_generation(root):
    """A reinstall during an update's ack window must still win after rollback."""
    clock = Clock()
    activated_a(root, clock)                           # older generation A runs
    ma.activate(root, B, probe=ok, clock=clock)        # updater mid-switch, live lease
    assert ma.reconcile_install(root, clock=clock) == "busy"
    assert ms.active_launch(root) is None              # flat runs, so B never acks
    clock.now += ma.DEFAULT_ACK_SECONDS + 1
    assert ma.recover(root, clock=clock) == "rolled_back"
    assert ma.read_active(root)["current"] == A        # pre-install reference restored
    assert ma.generation_shadowed(root) is True
    assert ms.active_launch(root) is None              # the stale generation stays shadowed
    txn = ma.activate(root, B, probe=ok, clock=clock)  # a later activation still wins
    ma.acknowledge(root, txn, B, clock=clock)
    assert ma.generation_shadowed(root) is False


def test_updater_running_estimate_honours_shadow_while_busy(root):
    """The updater's baseline is the flat tree the launcher runs, not a shadowed generation."""
    import auto_update
    clock = Clock()
    activated_a(root, clock)
    assert auto_update.managed_running_commit(root) == A   # legacy: generation runs
    assert auto_update._running_tree(root) == (root / "releases" / A, A)
    ma.activate(root, B, probe=ok, clock=clock)            # updater mid-switch, live lease
    assert ma.reconcile_install(root, clock=clock) == "busy"
    assert ms.active_launch(root) is None                  # launcher runs the flat tree
    assert auto_update.managed_running_commit(root) is None
    assert auto_update._running_tree(root) == (None, None)  # flat tree has no revision marker
