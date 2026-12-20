"""release_class decides the develop regression gate lane (#1021).

Owner policy (29 Nov 2026): only MAJOR/MINOR bumps carry the full cross-platform
gate; a PATCH-class push qualifies instantly. An unreadable range must fail safe
to ``minor_major`` so the gate still runs. Offline: no git, network or GUI.
"""
from __future__ import annotations

import re

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_release_class", ROOT / "scripts" / "ci" / "release_class.py"
)
release_class = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_class)

VERSION = "MAJOR = {major}\nMINOR = {minor}\nPATCH = {patch}\n"


def _stub(monkeypatch, before, after):
    sources = {"before": before, "after": after}
    monkeypatch.setattr(release_class, "_version_source", sources.__getitem__)


def test_patch_progress_does_not_trigger_the_full_gate(monkeypatch):
    _stub(monkeypatch, VERSION.format(major=1, minor=2, patch=9),
          VERSION.format(major=1, minor=2, patch=10))
    assert release_class.classify("before", "after") == "patch"


def test_minor_bump_runs_the_full_gate(monkeypatch):
    _stub(monkeypatch, VERSION.format(major=1, minor=2, patch=9),
          VERSION.format(major=1, minor=3, patch=0))
    assert release_class.classify("before", "after") == "minor_major"


def test_major_bump_runs_the_full_gate(monkeypatch):
    _stub(monkeypatch, VERSION.format(major=1, minor=2, patch=9),
          VERSION.format(major=2, minor=0, patch=0))
    assert release_class.classify("before", "after") == "minor_major"


def test_unknown_range_fails_safe_to_the_full_gate(monkeypatch):
    def boom(ref):
        raise OSError("no such ref")

    monkeypatch.setattr(release_class, "_version_source", boom)
    assert release_class.classify("before", "after") == "minor_major"


def test_incomplete_version_constants_fail_safe(monkeypatch):
    _stub(monkeypatch, "MAJOR = 1\nMINOR = 2\n",
          VERSION.format(major=1, minor=2, patch=10))
    assert release_class.classify("before", "after") == "minor_major"


def test_cli_prints_the_class_line(monkeypatch, capsys):
    _stub(monkeypatch, VERSION.format(major=1, minor=2, patch=9),
          VERSION.format(major=1, minor=2, patch=10))
    assert release_class.main(["--before", "before", "--after", "after"]) == 0
    assert capsys.readouterr().out == "class=patch\nmajor=false\n"


def test_develop_gate_wires_the_classifier_and_fails_closed():
    workflow = (ROOT / ".github/workflows/develop-regressions.yml").read_text("utf-8")
    assert "scripts/ci/release_class.py --before" in workflow
    assert "inputs.full == true && needs.classify.outputs.class == 'minor_major'" in workflow
    assert 'test "$CLASSIFY" = success' in workflow
    assert "PATCH-class push" in workflow



def test_coalesced_minor_still_requires_full_gate(monkeypatch):
    sources = {"green": VERSION.format(major=2, minor=3, patch=999),
               "minor": VERSION.format(major=2, minor=4, patch=0),
               "tip": VERSION.format(major=2, minor=4, patch=1)}
    monkeypatch.setattr(release_class, "_version_source", sources.__getitem__)
    assert release_class.classify("minor", "tip") == "patch"
    assert release_class.classify("green", "tip") == "minor_major"


def test_workflow_classifies_after_cumulative_history_selection():
    workflow = (ROOT / ".github/workflows/develop-regressions.yml").read_text("utf-8")
    selection = workflow.index('BASE="$checked"')
    history = workflow.index('scripts/ci/check_version_history.py --before "$BASE"')
    classify = workflow.index('scripts/ci/release_class.py --before "$BASE"')
    assert selection < history < classify
    assert workflow.count("scripts/ci/release_class.py --before") == 1


@pytest.mark.parametrize("before, after, expected", [
    ((2, 5, 227), (2, 5, 228), False),
    ((2, 5, 227), (2, 6, 0), False),
    ((2, 5, 227), (3, 0, 0), True),
])
def test_only_a_major_change_requires_the_browser_journeys(monkeypatch, before, after, expected):
    _stub(monkeypatch, VERSION.format(major=before[0], minor=before[1], patch=before[2]),
          VERSION.format(major=after[0], minor=after[1], patch=after[2]))
    assert release_class.major_changed("before", "after") is expected


def test_unreadable_versions_fail_safe_to_running_the_browser_journeys(monkeypatch):
    def boom(_ref):
        raise OSError("no git")

    monkeypatch.setattr(release_class, "_version_source", boom)
    assert release_class.major_changed("before", "after") is True


def test_main_prints_class_then_major(monkeypatch, capsys):
    _stub(monkeypatch, VERSION.format(major=2, minor=5, patch=1), VERSION.format(major=3, minor=0, patch=0))
    assert release_class.main(["--before", "before", "--after", "after"]) == 0
    assert capsys.readouterr().out.splitlines() == ["class=minor_major", "major=true"]


def test_only_batch_caller_runs_expensive_lanes_and_deferred_push_is_not_green():
    workflow = (ROOT / ".github/workflows/develop-regressions.yml").read_text("utf-8")
    assert workflow.count("inputs.full == true && needs.classify.outputs.class == 'minor_major'") == 2
    assert 'if [ "$FORCE_FULL" != true ]; then' in workflow
    # The branch ends at the shell `fi` line, not at "fi" inside "qualification".
    deferred = re.split(r"\n\s*fi\n", workflow.split('if [ "$FORCE_FULL" != true ]; then', 1)[1], maxsplit=1)[0]
    assert "exit 1" in deferred
    assert 'git merge-base --is-ancestor "$promoted" "$GITHUB_SHA"' in workflow
