"""Pending "Next" build identity: write side, read side and header badge (#1975)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as A  # noqa: E402
import update_facts as uf  # noqa: E402
import update_status as us  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
VERSION_SOURCE = 'MAJOR = 2\nMINOR = 4\nPATCH = 41\nBUILD_ALLOCATION = "x" * 40\n'


def make_stage(tmp_path, *, sha=SHA, date="2026-12-01 1234", version_source=VERSION_SOURCE):
    stage_root = tmp_path / "staged"
    stage = stage_root / sha[:12]
    (stage / "src").mkdir(parents=True)
    if version_source is not None:
        (stage / "src" / "version.py").write_text(version_source, encoding="utf-8")
    if date is not None:
        (stage / "src" / ".smoothcast-build").write_text(f"{sha}\n{date}\n", encoding="utf-8")
    stage_root.mkdir(parents=True, exist_ok=True)
    (stage_root / "staged.json").write_text(json.dumps({"commit": sha}), encoding="utf-8")
    return stage_root, stage


class FakeBadge:
    def __init__(self):
        self.calls = []
        self.label_text = None
        self.visible = None
        self.sensitive = None

    def set_label(self, text):
        self.calls.append(("label", text))
        self.label_text = text

    def set_visible(self, value):
        self.calls.append(("visible", value))
        self.visible = value

    def set_sensitive(self, value):
        self.calls.append(("sensitive", value))
        self.sensitive = value

    def set_tooltip_text(self, _text):
        pass


# --- write side --------------------------------------------------------------

def test_record_candidate_identity_stores_patch_datetime_and_release_name(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    A.record_candidate_identity(stage_root, SHA, stage)
    label = json.loads((stage_root / "staged.json").read_text(encoding="utf-8"))["candidate_identity"]
    assert label.startswith("v2.4.41 - 2026-12-01 1234 - ")
    assert us.UpdateFacts().candidate_label is None


def test_record_candidate_identity_keeps_other_fields_and_is_idempotent(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    (stage_root / "staged.json").write_text(json.dumps(
        {"commit": SHA, "qualified": True, "checked_at": 7, "restart_scope": {"scope": "none"}}),
        encoding="utf-8")
    A.record_candidate_identity(stage_root, SHA, stage)
    first = (stage_root / "staged.json").read_text(encoding="utf-8")
    data = json.loads(first)
    assert data["qualified"] is True and data["checked_at"] == 7 and data["restart_scope"] == {"scope": "none"}
    A.record_candidate_identity(stage_root, SHA, stage)
    assert (stage_root / "staged.json").read_text(encoding="utf-8") == first
    if os.name != "nt":
        assert (stage_root / "staged.json").stat().st_mode & 0o777 == 0o600


def test_record_candidate_identity_rejects_other_commit_and_unreadable_stage(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    A.record_candidate_identity(stage_root, OTHER, stage)
    assert "candidate_identity" not in json.loads((stage_root / "staged.json").read_text(encoding="utf-8"))
    stage_root, stage = make_stage(tmp_path / "b", sha=OTHER, version_source=None)
    A.record_candidate_identity(stage_root, OTHER, stage)
    assert "candidate_identity" not in json.loads((stage_root / "staged.json").read_text(encoding="utf-8"))


# --- read side ---------------------------------------------------------------

def test_candidate_label_for_reads_the_marker(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    A.record_candidate_identity(stage_root, SHA, stage)
    label = uf.candidate_label_for(stage_root, SHA)
    assert label and label.startswith("v2.4.41 - ")
    assert uf.candidate_label_for(stage_root, OTHER) is None


def test_candidate_label_for_falls_back_to_the_staged_checkout(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    # No write-side record; the reader composes the label from the checkout.
    assert uf.candidate_label_for(stage_root, SHA).startswith("v2.4.41 - ")


def test_facts_expose_candidate_label(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    A.record_candidate_identity(stage_root, SHA, stage)
    root = tmp_path / "app"
    root.mkdir()
    facts = uf.facts_for_preferences({}, root=root, stage_root=stage_root)
    assert facts.staged_commit == SHA and facts.candidate_label.startswith("v2.4.41")


def test_hostile_identity_is_dropped_on_the_read_side(tmp_path):
    stage_root, stage = make_stage(tmp_path)
    for hostile in ("<b>pwn</b>", "line\nbreak", "x" * 400, "caf\u00e9", 5):
        (stage_root / "staged.json").write_text(json.dumps(
            {"commit": SHA, "candidate_identity": hostile}), encoding="utf-8")
        assert uf._candidate_label({"candidate_identity": hostile}) is None
        # The marker is rejected; the reader falls back to a freshly composed,
        # safe label rather than ever surfacing the hostile string.
        composed = uf.candidate_label_for(stage_root, SHA)
        assert composed is None or composed.startswith("v2.4.41 - ")


# The GTK header badge (update_button) was deleted with the window (#2007); the web
# update card reads the same candidate label from the update snapshot below.

def test_update_installed_snapshot_carries_the_label_off_thread(tmp_path):
    from update_installed import InstalledRunner
    def unexpected(*args, **kwargs):
        raise AssertionError("snapshot must not fetch or stage a candidate")
    runner = InstalledRunner(
        tmp_path, stage_root=tmp_path / "stage", installed_rev=unexpected,
        latest=unexpected, stage=unexpected, spawn_apply=unexpected)
    label = "v2.4.41 - 2026-12-01 1234 - swift-axe"
    runner._set("available", "ready", 1, SHA, "v2.4.41+g" + SHA[:12],
                label, restart_scope="none")
    snap = runner.snapshot()
    assert snap["candidate_label"] == label
    assert snap["restart_scope"] == "none"


def test_source_runner_snapshot_has_no_next_label():
    from update_action import UpdateRunner
    runner = object.__new__(UpdateRunner)
    import threading
    runner._lock = threading.Lock()
    runner.state, runner.message, runner.behind, runner.channel = "idle", "Not checked yet.", 0, "develop"
    runner.target_version = None
    assert runner.snapshot().get("candidate_label") is None
