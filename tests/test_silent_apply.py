"""Displayed identity after a silent no-restart apply (#1976, owner decision 2b)."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import applied_identity as ai
import version

OLD, NEW = "a" * 40, "b" * 40


@pytest.fixture
def proc(tmp_path, linux_receipt_metadata):
    pid = os.getpid()
    d = tmp_path / "proc"
    (d / str(pid)).mkdir(parents=True)
    (d / str(pid) / "stat").write_text("1 (x) " + " ".join(["0"] * 19 + ["77"]))
    (d / "sys/kernel/random").mkdir(parents=True)
    (d / "sys/kernel/random/boot_id").write_text("boot")
    return d


def test_display_advances_but_running_stays_frozen(tmp_path, proc, monkeypatch):
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    cache, root = tmp_path / "c", tmp_path / "app"
    cache.mkdir(mode=0o700), root.mkdir()
    assert ai.displayed_revision(cache, root=root, proc=proc) == OLD
    assert ai.record(cache, root=root, applied=NEW, proc=proc)
    assert ai.displayed_revision(cache, root=root, proc=proc) == NEW
    assert ai.displayed_label(cache, root=root, proc=proc) == version.build_label(NEW)
    assert version.RUNNING_REVISION == OLD
    assert version.running_label() == version.build_label(OLD)


def test_receipt_not_inherited_by_other_process_or_root(tmp_path, proc, monkeypatch):
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    cache, root = tmp_path / "c", tmp_path / "app"
    cache.mkdir(mode=0o700), root.mkdir()
    ai.record(cache, root=root, applied=NEW, proc=proc)
    (proc / str(os.getpid()) / "stat").write_text("1 (x) " + " ".join(["0"] * 19 + ["99"]))
    assert ai.displayed_revision(cache, root=root, proc=proc) == OLD
    (proc / str(os.getpid()) / "stat").write_text("1 (x) " + " ".join(["0"] * 19 + ["77"]))
    assert ai.displayed_revision(cache, root=tmp_path / "other", proc=proc) == OLD


def test_invalid_applied_revision_is_rejected(tmp_path, proc):
    cache = tmp_path / "c"
    cache.mkdir(mode=0o700)
    assert not ai.record(cache, root=tmp_path, applied="nope", proc=proc)


@pytest.mark.parametrize("state, target, expected", [
    ("settled", NEW, True), ("acked", NEW, False),
    ("rolled_back", NEW, False), ("settled", OLD, False),
    ("rolled_back", "c" * 40, True), ("aborted", "c" * 40, True),
    ("probed", "c" * 40, True),
])
def test_confirmed_identity_requires_exact_settled_journal_and_actual_semver(
        tmp_path, proc, monkeypatch, state, target, expected):
    import update_managed
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    install, cache = tmp_path / "install", tmp_path / "cache"
    app = install / "releases" / OLD
    candidate = install / "releases" / NEW
    (candidate / "src").mkdir(parents=True)
    app.mkdir()
    cache.mkdir(mode=0o700)
    (candidate / "src" / ".smoothcast-build").write_text(NEW + "\n2026-12-05 0415\n")
    (candidate / "src" / "version.py").write_text("MAJOR = 2\nMINOR = 6\nPATCH = 999\n")
    monkeypatch.setattr(update_managed, "managed_snapshot", lambda _: (NEW, OLD, state, target))
    assert ai.record(cache, root=install, applied=NEW, proc=proc)
    identity = ai.confirmed_identity(app, cache=cache, proc=proc)
    if expected:
        assert identity["revision"] == NEW and identity["version"] == "2.6.999"
        assert identity["label"].startswith("v2.6.999 - 2026-12-05 0415")
        assert version.RUNNING_REVISION == OLD
    else:
        assert identity is None


@pytest.mark.parametrize("platform", ["windows", "macos", None])
def test_unsupported_host_cannot_admit_linux_silent_primary(tmp_path, monkeypatch, platform):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "setup"))
    import auto_update
    import launch

    monkeypatch.setattr(auto_update, "target_name", lambda: platform)

    def forbidden(*args, **kwargs):
        pytest.fail("unsupported host must not enumerate or select a primary")

    monkeypatch.setattr(launch, "gui_instances", forbidden)
    assert auto_update._silent_primary(tmp_path) is None
    assert auto_update._silent_primary(tmp_path, include_self=True) is None
