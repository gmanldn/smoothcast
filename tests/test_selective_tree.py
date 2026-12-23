from dataclasses import replace
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from selective_plan import Receipt, Ticket, plan  # noqa: E402
from selective_tree import CandidateError, build  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def history(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    (tmp_path / "base").write_text("base")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    commits = []
    for name in ("a", "b", "c"):
        (tmp_path / name).write_text(name)
        git(tmp_path, "add", name)
        git(tmp_path, "commit", "-qm", name)
        commits.append(git(tmp_path, "rev-parse", "HEAD"))
    head = commits[-1]
    digest = "f" * 64
    tickets = [Ticket(i, sha, digest, frozenset({name}), frozenset(), True,
                      Receipt(sha, head, digest, 1, name != "b"),
                      frozenset({f"tests/test_{name}.py"}))
               for i, (name, sha) in enumerate(zip("abc", commits), 1)]
    return tmp_path, base, head, tickets


def make_plan(repo, base, head, tickets):
    return plan(base, head, tickets, already_staged=frozenset(),
                is_ancestor=lambda a, b: git(repo, "merge-base", a, b) == a)


def test_build_excludes_red_delta_and_never_changes_checkout_or_index(history):
    repo, base, head, tickets = history
    before = git(repo, "write-tree")
    (repo / "dirty").write_text("local user data")
    result = build(repo, make_plan(repo, base, head, tickets), tickets, already_staged=frozenset())
    assert git(repo, "ls-tree", "--name-only", result).splitlines() == ["a", "base", "c"]
    assert git(repo, "show", f"{result}:c") == "c"
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "write-tree") == before
    assert (repo / "dirty").read_text() == "local user data"
    assert result == build(repo, make_plan(repo, base, head, tickets), tickets, already_staged=frozenset())


def test_missing_inventory_and_false_path_scope_refuse(history):
    repo, base, head, tickets = history
    missing = [tickets[0], tickets[2]]
    with pytest.raises(CandidateError, match="incomplete"):
        build(repo, make_plan(repo, base, head, missing), missing, already_staged=frozenset())
    wrong = [tickets[0], replace(tickets[1], paths=frozenset({"other"})), tickets[2]]
    with pytest.raises(CandidateError, match="declared paths"):
        build(repo, make_plan(repo, base, head, wrong), wrong, already_staged=frozenset())


def test_rejects_forged_plan_and_nonregular_delta(history):
    repo, base, head, tickets = history
    proposed = make_plan(repo, base, head, tickets)
    with pytest.raises(CandidateError, match="inconsistent"):
        build(repo, replace(proposed, selected=(1, 2, 3)), tickets, already_staged=frozenset())
    blob = git(repo, "hash-object", "base")
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},link")
    git(repo, "commit", "-qm", "symlink")
    tip = git(repo, "rev-parse", "HEAD")
    tickets = [replace(t, receipt=replace(t.receipt, snapshot=tip)) for t in tickets]
    tickets.append(Ticket(4, tip, "f" * 64, frozenset({"link"}), frozenset(), True,
                          Receipt(tip, tip, "f" * 64, 1, True),
                          frozenset({"tests/test_link.py"})))
    with pytest.raises(CandidateError, match="non-regular"):
        build(repo, make_plan(repo, base, tip, tickets), tickets, already_staged=frozenset())


def test_selected_change_to_the_canonical_version_source_is_refused(history):
    repo, base, head, tickets = history
    (repo / "src").mkdir()
    (repo / "src/version.py").write_text('VERSION = "9.9.9"\n')
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "owner release edit")
    tip = git(repo, "rev-parse", "HEAD")
    tickets = [replace(t, receipt=replace(t.receipt, snapshot=tip)) for t in tickets]
    tickets.append(Ticket(4, tip, "f" * 64, frozenset({"src/version.py"}), frozenset(), True,
                          Receipt(tip, tip, "f" * 64, 1, True),
                          frozenset({"tests/test_version.py"})))
    with pytest.raises(CandidateError, match="canonical version"):
        build(repo, make_plan(repo, base, tip, tickets), tickets, already_staged=frozenset())
