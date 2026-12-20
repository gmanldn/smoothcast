"""Opt-in per-process gh call tally by endpoint family (#5695)."""
from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent  # noqa: E402
import gh_tally  # noqa: E402
import ticket_digest as td  # noqa: E402


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("SC_GH_TALLY", raising=False)
    gh_tally.reset()
    yield
    gh_tally.reset()


def _report() -> str:
    out = io.StringIO()
    gh_tally.report(out)
    return out.getvalue()


@pytest.mark.parametrize("args, label", [
    (["api", "repos/o/r/issues/comments?since=2026&per_page=100&page=3"], "GET issues/comments"),
    (["api", "repos/o/r/issues/5601/comments"], "GET issues/#/comments"),
    (["api", "-X", "POST", "repos/o/r/issues/5601/comments", "-f", "body=SECRET"], "POST issues/#/comments"),
    (["api", "-X", "DELETE", "repos/o/r/issues/7/labels/in-flight"], "DELETE issues/#/labels/in-flight"),
    (["api", "repos/o/r/issues/7/assignees", "-f", "assignees[]=x"], "POST issues/#/assignees"),
    (["api", "user"], "GET user"),
    (["pr", "list", "--state", "all", "-L", "5"], "gh pr list"),
])
def test_family_collapses_numbers_and_never_keeps_bodies(args, label):
    assert gh_tally.family(args) == label
    assert "SECRET" not in gh_tally.family(args)


def test_unset_counts_and_prints_nothing(monkeypatch):
    seen = []
    monkeypatch.setattr(td.subprocess, "run", lambda *a, **k: seen.append(a) or subprocess.CompletedProcess(a, 0, "{}", ""))
    monkeypatch.setattr(td.shutil, "which", lambda name: "/usr/bin/gh")
    td._run_gh(["api", "user"])
    assert seen and _report() == ""


def test_enabled_tallies_every_seam_by_family(monkeypatch):
    monkeypatch.setenv("SC_GH_TALLY", "1")
    monkeypatch.setattr(td.shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(td.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "{}", ""))
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    for _ in range(3):
        agent.gh("user")
    agent.gh("repos/o/r/issues/9/comments")
    agent.gh_cli("pr", "list")
    text = _report()
    assert "gh call tally (5 calls)" in text
    assert text.index("GET user") < text.index("GET issues/#/comments")  # most common first
    assert "    3  GET user" in text and "    1  gh pr list" in text


def test_failed_gh_calls_are_still_counted(monkeypatch):
    monkeypatch.setenv("SC_GH_TALLY", "1")
    monkeypatch.setattr(td.shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(td.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
    with pytest.raises(td.DigestError):
        td._run_gh(["api", "user"])
    assert "    1  GET user" in _report()


def test_process_exit_prints_the_tally(tmp_path):
    code = ("import sys; sys.path.insert(0,'scripts'); import gh_tally; "
            "gh_tally.note(['api','repos/o/r/issues/1/comments']); gh_tally.note(['api','user'])")
    root = Path(__file__).resolve().parents[1]
    on = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                        env={"SC_GH_TALLY": "1", "PATH": ""})
    off = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                         env={"PATH": ""})
    assert "gh call tally (2 calls)" in on.stderr and "GET issues/#/comments" in on.stderr
    assert off.stderr == ""
