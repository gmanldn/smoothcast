"""Conflict-marker guard (#700, #3441): a marker line must never reach develop again."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import conflict_markers as cm  # noqa: E402
import impact_select as imp  # noqa: E402
from test_agent_lifecycle import agent, commit, github_pr, run, seed_git, ticket  # noqa: E402

OPEN, MID, BASE, CLOSE = "<" * 7 + " HEAD", "=" * 7, "|" * 7 + " base", ">" * 7 + " origin/develop"
ROOT = Path(__file__).resolve().parents[1]


def test_every_marker_line_of_a_block_is_reported():
    assert cm.marker_lines(f"x = 1\n{OPEN}\na\n{MID}\nb\n{CLOSE}\n") == [2, 4, 6]
    assert cm.marker_lines(f"{OPEN}\na\n{BASE}\no\n{MID}\nb\n{CLOSE}\n") == [1, 3, 5, 7]  # diff3 style
    assert cm.marker_lines("<" * 7 + "\n" + ">" * 7 + "\n") == [1, 2]  # bare markers


def test_lone_open_or_close_markers_are_refused():
    assert cm.marker_lines(f"{OPEN}\nonly open\n") == [1]
    assert cm.marker_lines(f"text\n{CLOSE}\n") == [2]


def test_underlines_indented_and_prose_are_not_markers():
    assert cm.marker_lines("Title\n=======\ntext\n") == []  # ======= outside a block
    assert cm.marker_lines(f"{MID}\ntext\n") == []
    assert cm.marker_lines(f"  {OPEN}\n  {MID}\n  {CLOSE}\n") == []  # not at column 0
    assert cm.marker_lines("x = '<<<<<<< HEAD'\n<<<<<<<<< nine\n") == []


def test_scan_names_files_and_lines_and_main_exits_nonzero(tmp_path, capsys):
    (tmp_path / "bad.py").write_text(f"ok\n{OPEN}\n{MID}\n{CLOSE}\n")
    (tmp_path / "ok.py").write_text("x = 1\n")
    hits = cm.scan(["bad.py", "ok.py", "gone.py"], tmp_path)
    assert hits == [("bad.py", [2, 3, 4])]
    assert cm.describe(hits) == "bad.py lines 2, 3, 4"
    bad, ok = str(tmp_path / "bad.py"), str(tmp_path / "ok.py")  # absolute paths ignore ROOT
    assert cm.main([bad, ok]) == 1
    assert f"{bad} lines 2, 3, 4" in capsys.readouterr().err
    assert cm.main([ok]) == 0


def test_the_tracked_tree_scanner_used_by_fast_ci_runs_cleanly_on_this_file():
    """The verify.yml step pipes tracked files into the CLI; it must not flag its own sources."""
    own = ["scripts/ci/conflict_markers.py", "tests/test_conflict_markers.py"]
    assert cm.scan(own, ROOT) == []
    step = (ROOT / ".github/workflows/verify.yml").read_text()
    assert "python scripts/ci/conflict_markers.py" in step


def test_unparsable_source_warns_loudly_naming_the_file(tmp_path, capsys):
    for rel, text in {"src/a.py": "A = 1\n", "tests/test_a.py": f"import a\n{OPEN}\n{MID}\n{CLOSE}\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sel = imp.select(["src/a.py"], tmp_path)
    err = capsys.readouterr().err
    assert sel.full and "WARNING" in err and "tests/test_a.py" in err and "FULL" in err


def test_parsable_tree_prints_no_warning(tmp_path, capsys):
    for rel, text in {"src/a.py": "A = 1\n", "tests/test_a.py": "import a\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    assert not imp.select(["src/a.py"], tmp_path).full
    assert "WARNING" not in capsys.readouterr().err


# ---- agent.py ship: always on, even with --skip-checks and on the queue path -----------------

@pytest.fixture
def shipper(monkeypatch, tmp_path):
    monkeypatch.setenv("SC_WORKTREE_POOL", str(tmp_path / "worktrees"))
    monkeypatch.setattr(agent, "primary_checkout_refusal", lambda: "")
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "ensure_task_scope", lambda task, changed: True)
    monkeypatch.setattr(agent, "begin_ship_lease", lambda task, changed: True)
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {})
    remote, _first, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    monkeypatch.setattr(agent, "gh_cli", lambda *a: pytest.fail(f"must not reach GitHub: {a}"))
    monkeypatch.setattr(agent, "complete_ticket_pr", lambda *a: pytest.fail("must not open a PR"))
    monkeypatch.setattr(agent, "run_headless_check",
                        lambda *a, **k: pytest.fail("checks must not be needed to refuse markers"))
    github_pr(monkeypatch, worker, remote)
    monkeypatch.setattr(agent, "complete_ticket_pr", lambda *a: pytest.fail("must not open a PR"))
    return task, worker, remote


@pytest.mark.parametrize("flags", [["--skip-checks"], ["--queue", "--skip-checks"]])
def test_ship_refuses_conflict_markers_without_permit_or_checks(shipper, capsys, flags):
    task, worker, remote = shipper
    commit(worker, "src/merged.py", f"A = 1\n{OPEN}\nB = 2\n{MID}\nB = 3\n{CLOSE}\n")
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship", *flags])) == 1
    out = capsys.readouterr().out
    assert "CONFLICT MARKERS" in out and "src/merged.py lines 2, 4, 6" in out
    assert "pending_pr" not in task  # nothing queued
    assert subprocess.run(["git", "-C", str(remote), "rev-parse", "--verify", "-q",
                           f"refs/heads/{task['branch']}"], capture_output=True).returncode != 0
    assert "[sc-auto-patch]" not in run(worker, "log", "--format=%s", "origin/develop..HEAD")
