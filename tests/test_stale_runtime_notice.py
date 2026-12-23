"""Stale-runtime notice contracts (#540, #3057) on the web replacement (#3394, #2007).

The desktop ``_show_stale_runtime_notice`` toast is gone; ``runtime_staleness.status``
is its GTK-free successor and is recomputed on every read, so rollback needs no latch.
Basic same/new version and revision cases live in ``tests/test_runtime_staleness.py``.
No network, receiver, user config or real process is touched.
"""
from __future__ import annotations

import json

import runtime_staleness

OLD, NEW = "a" * 40, "b" * 40


def _tree(root, *, ver="3.0.1", head=OLD):
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "version.py").write_text(
        "MAJOR = {}\nMINOR = {}\nPATCH = {}\n".format(*ver.split(".")), encoding="utf-8")
    if head is not None:
        (root / ".git").mkdir(exist_ok=True)
        (root / ".git" / "HEAD").write_text(head + "\n", encoding="ascii")
    return root


def test_rollback_to_running_generation_clears_the_notice_and_allows_rewarning(tmp_path):
    """A safe rollback must not leave a false restart-required notice."""
    root = _tree(tmp_path, head=NEW)
    status = lambda: runtime_staleness.status(root, running_version="3.0.1", running_revision=OLD)  # noqa: E731
    assert status()["stale"] is True
    _tree(tmp_path, head=OLD)
    assert status() == {"stale": False}
    _tree(tmp_path, head=NEW)
    assert status()["stale"] is True


def test_returning_to_running_version_clears_the_notice_without_git_metadata(tmp_path):
    root = _tree(tmp_path, ver="9.9.9", head=None)
    status = lambda: runtime_staleness.status(root, running_version="3.0.1", running_revision="")  # noqa: E731
    assert status()["stale"] is True and status()["kind"] == "version"
    _tree(tmp_path, ver="3.0.1", head=None)
    assert status() == {"stale": False}


def test_missing_git_metadata_does_not_fabricate_a_new_version(tmp_path):
    root = _tree(tmp_path, head=None)
    assert runtime_staleness.status(root, running_version="3.0.1",
                                    running_revision=OLD) == {"stale": False}


def test_installed_copy_ignores_recorded_checkout_marker(tmp_path):
    """#3057: a recorded local checkout must never produce an 'Available local' notice."""
    decoy = _tree(tmp_path / "decoy", ver="9.9.9", head=NEW)
    installed = _tree(tmp_path / "installed", ver="3.0.1", head=None)
    (installed / "src" / ".smoothcast-source").write_text(json.dumps(str(decoy)))
    assert runtime_staleness.status(installed, running_version="3.0.1",
                                    running_revision="") == {"stale": False}
