"""The staged build's pane fingerprints reach the /api/update snapshot (#6985, #6927).

Producer: setup/auto_update.record_candidate_panes writes ``candidate_panes`` into staged.json.
Consumer: the not-joined page's ``aheadUnchanged(status)``. Only an exact, well-formed
{schema, panes} for the exact staged commit is published; anything else is None (splash).
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import update_facts as uf  # noqa: E402
import update_installed as U  # noqa: E402

TIP = "a" * 40
PANES = {"schema": 1, "panes": {"*": "0123456789ab", "audioPanel": "ba9876543210"}}


def _marker(tmp_path, **extra):
    (tmp_path / "staged.json").write_text(json.dumps({"commit": TIP, **extra}), encoding="utf-8")
    return tmp_path


def test_exact_stage_publishes_its_panes(tmp_path):
    assert uf.candidate_panes_for(_marker(tmp_path, candidate_panes=PANES), TIP) == PANES


@pytest.mark.parametrize("bad", [
    None, "x", [], {}, {"schema": 1}, {"panes": {"*": "0123456789ab"}},
    {"schema": True, "panes": {"*": "0123456789ab"}},
    {"schema": 1, "panes": {"*": "XYZ"}}, {"schema": 1, "panes": {"BAD KEY": "0123456789ab"}},
    {"schema": 1, "panes": {f"p{i}": "0123456789ab" for i in range(7)}},
    {"schema": 1, "panes": []},
])
def test_malformed_panes_are_dropped(tmp_path, bad):
    assert uf.candidate_panes_for(_marker(tmp_path, candidate_panes=bad), TIP) is None


def test_panes_for_another_commit_or_missing_marker_are_not_published(tmp_path):
    root = _marker(tmp_path, candidate_panes=PANES)
    assert uf.candidate_panes_for(root, "b" * 40) is None
    assert uf.candidate_panes_for(tmp_path / "nope", TIP) is None


def _runner(tmp_path):
    candidate = tmp_path / TIP[:12]
    (candidate / "src").mkdir(parents=True)
    return U.InstalledRunner(
        "/app", stage_root=tmp_path, installed_rev=lambda _r: "b" * 40, latest=lambda: TIP,
        stage=lambda _root, _tip: candidate, spawn_apply=lambda *_: True)


def test_available_snapshot_carries_matching_and_non_matching_panes_verbatim(tmp_path):
    """The page decides unchanged-vs-changed; the host passes both through untouched."""
    changed = {"schema": 1, "panes": {"*": "0123456789ab", "audioPanel": "ffffffffffff"}}
    for panes in (PANES, changed):
        root = tmp_path / panes["panes"]["audioPanel"]
        root.mkdir()
        _marker(root, candidate_panes=panes)
        snap = _runner(root).check()
        assert snap["state"] == "available" and snap["candidate_panes"] == panes


def test_snapshot_without_published_panes_says_none(tmp_path):
    snap = _runner(tmp_path).check()
    assert snap["state"] == "available" and snap["candidate_panes"] is None


def test_panes_are_not_published_for_a_current_install(tmp_path):
    _marker(tmp_path, candidate_panes=PANES)
    runner = _runner(tmp_path)
    runner._latest = lambda: "b" * 40
    assert runner.check()["candidate_panes"] is None
