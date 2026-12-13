"""CI 2: real Git-object candidate repair without checkout/ref mutation."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from selective_tree import CandidateError, repair_tree


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def history(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/version.py").write_text("2.7.0")
    (tmp_path / "bug").write_text("old")
    (tmp_path / "remove").write_text("obsolete")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-qb", "candidate")
    (tmp_path / "src/version.py").write_text("2.8.0")
    git(tmp_path, "commit", "-qam", "pin release")
    candidate = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-qb", "develop", base)
    (tmp_path / "unrelated").write_text("newer work")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "unrelated integration")
    (tmp_path / "bug").write_text("fixed")
    (tmp_path / "remove").unlink()
    (tmp_path / "new").write_text("regression")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "repair")
    source = git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "later").write_text("more work")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "later integration")
    develop = git(tmp_path, "rev-parse", "HEAD")
    return tmp_path, candidate, source, develop


PATHS = frozenset({"bug", "remove", "new"})


def test_repair_preserves_version_excludes_unrelated_work_and_never_moves_refs(history):
    repo, candidate, source, develop = history
    before = git(repo, "write-tree")
    refs = git(repo, "show-ref")
    (repo / "dirty").write_text("user data")
    result = repair_tree(repo, candidate, source, develop, paths=PATHS)
    assert git(repo, "show", f"{result}:src/version.py") == "2.8.0"
    assert git(repo, "show", f"{result}:bug") == "fixed"
    assert git(repo, "show", f"{result}:new") == "regression"
    assert git(repo, "ls-tree", "--name-only", result).splitlines() == ["bug", "new", "src"]
    assert git(repo, "show-ref") == refs
    assert git(repo, "rev-parse", "HEAD") == develop
    assert git(repo, "write-tree") == before
    assert (repo / "dirty").read_text() == "user data"
    assert result == repair_tree(repo, candidate, source, develop, paths=PATHS)


@pytest.mark.parametrize("paths", [frozenset({"bug"}), frozenset({"bug", "remove", "new", "later"}),
                                   frozenset(), frozenset({"../bad"})])
def test_repair_refuses_unknown_or_forged_scope(history, paths):
    repo, candidate, source, develop = history
    with pytest.raises(CandidateError, match="paths"):
        repair_tree(repo, candidate, source, develop, paths=paths)


def test_repair_refuses_unintegrated_source_and_abbreviated_identity(history):
    repo, candidate, source, develop = history
    with pytest.raises(CandidateError, match="not integrated"):
        repair_tree(repo, candidate, source, candidate, paths=PATHS)
    with pytest.raises(CandidateError, match="full immutable"):
        repair_tree(repo, candidate, source[:12], develop, paths=PATHS)


def test_repair_refuses_a_tree_identity_that_is_not_a_commit(history):
    repo, candidate, source, develop = history
    tree = git(repo, "rev-parse", f"{candidate}^{{tree}}")
    with pytest.raises(CandidateError, match="not a commit"):
        repair_tree(repo, tree, source, develop, paths=PATHS)


def test_repair_refuses_conflicting_preimage(history):
    repo, candidate, source, develop = history
    git(repo, "checkout", "-q", "candidate")
    (repo / "bug").write_text("other change")
    git(repo, "commit", "-qam", "candidate repair conflicts")
    with pytest.raises(CandidateError, match="stale preimages"):
        repair_tree(repo, git(repo, "rev-parse", "HEAD"), source, develop, paths=PATHS)


def test_repair_refuses_version_change(history):
    repo, candidate, _, _ = history
    (repo / "src/version.py").write_text("2.7.99")
    git(repo, "commit", "-qam", "metadata")
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(CandidateError, match="release metadata"):
        repair_tree(repo, candidate, head, head, paths=frozenset({"src/version.py"}))


def test_repair_refuses_special_files(history):
    repo, candidate, _, _ = history
    blob = git(repo, "hash-object", "bug")
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},link")
    git(repo, "commit", "-qm", "non-regular repair")
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(CandidateError, match="non-regular"):
        repair_tree(repo, candidate, head, head, paths=frozenset({"link"}))


def test_repair_refuses_merge_commit(history):
    repo, candidate, _, _ = history
    git(repo, "merge", "--no-ff", "-m", "merge candidate", candidate)
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(CandidateError, match="single-parent"):
        repair_tree(repo, candidate, head, head, paths=frozenset({"bug"}))
