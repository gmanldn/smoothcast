"""CI 2: real Git-object candidate repair without checkout/ref mutation."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from selective_tree import CandidateError, repair_tree, repair_tree_series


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


def _blocker_repair_history(repo, *, chain=False, bad_version=False, dispositions=True):
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src/version.py").write_text('MAJOR = 2\nMINOR = 7\nPATCH = 1503\nBUILD_ALLOCATION = "' + "0" * 40 + '"\n')
    (repo / "portal-security.yml").write_text("mode: snapshot\n")
    (repo / "tests/test_portal_link_clarity.py").write_text("# snapshot preimage\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "pinned 2.8 candidate")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-qb", "candidate")
    (repo / "src/version.py").write_text('MAJOR = 2\nMINOR = 8\nPATCH = 0\nBUILD_ALLOCATION = "' + "1" * 40 + '"\n')
    git(repo, "add", "src/version.py")
    git(repo, "commit", "-qm", "pin 2.8.0 candidate")
    candidate = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-qb", "develop", base)
    (repo / "portal-security.yml").write_text("mode: newer develop\n")
    (repo / "tests/test_portal_link_clarity.py").write_text("# newer develop preimage\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "unrelated develop edits")
    (repo / "portal-security.yml").write_text("mode: earlier repair\n")
    (repo / "src/version.py").write_text('MAJOR = 2\nMINOR = 7\nPATCH = 1504\nBUILD_ALLOCATION = "' + "2" * 40 + '"\n')
    git(repo, "add", "portal-security.yml")
    git(repo, "add", "src/version.py")
    git(repo, "commit", "-qm", "earlier workflow repair (Refs #7500)")
    workflow_fix = git(repo, "rev-parse", "HEAD")
    (repo / "tests/test_portal_link_clarity.py").write_text("# later test repair\n")
    (repo / "src/version.py").write_text('MAJOR = 2\nMINOR = 7\nPATCH = 1505\nBUILD_ALLOCATION = "' + "3" * 40 + '"\n')
    git(repo, "add", "tests/test_portal_link_clarity.py")
    git(repo, "add", "src/version.py")
    message = "later portal test repair (Refs #7500)"
    if chain:
        message += f"\n\nSnapshot-supersedes: {workflow_fix} -- first bridge"
    git(repo, "commit", "-qm", message)
    test_fix = git(repo, "rev-parse", "HEAD")
    (repo / "tests/test_repair_regression.py").write_text("def test_repair_regression():\n    assert True\n")
    if bad_version:
        version = 'MAJOR = 99\nMINOR = 7\nPATCH = 1506\nBUILD_ALLOCATION = "' + "4" * 40 + '"\n'
    else:
        version = 'MAJOR = 2\nMINOR = 7\nPATCH = 1506\nBUILD_ALLOCATION = "' + "4" * 40 + '"\n'
    (repo / "src/version.py").write_text(version)
    git(repo, "add", "tests/test_repair_regression.py")
    git(repo, "add", "src/version.py")
    message = "compatible blocker repair (Refs #7500)\n\n"
    if chain:
        message += f"Snapshot-supersedes: {test_fix} -- second bridge"
    elif dispositions:
        message += (f"Snapshot-supersedes: {workflow_fix} -- workflow patch conflicts with pinned candidate\n"
                    f"Snapshot-supersedes: {test_fix} -- test patch conflicts with pinned candidate")
    git(repo, "commit", "-qm", message)
    compatible_fix = git(repo, "rev-parse", "HEAD")
    develop = compatible_fix
    return candidate, workflow_fix, test_fix, compatible_fix, develop


def test_repair_series_records_both_explicit_conflicts_and_applies_later_source(tmp_path):
    candidate, workflow_fix, test_fix, compatible_fix, develop = _blocker_repair_history(tmp_path)
    repairs = (
        (workflow_fix, frozenset({"portal-security.yml"})),
        (test_fix, frozenset({"tests/test_portal_link_clarity.py"})),
        (compatible_fix, frozenset({"tests/test_repair_regression.py"})),
    )
    before_head = git(tmp_path, "rev-parse", "HEAD")
    before_refs = git(tmp_path, "show-ref")
    result = repair_tree_series(tmp_path, candidate, repairs, develop, blocker=7500)
    assert result.applied == (compatible_fix,)
    assert result.dispositions == (
        (workflow_fix, compatible_fix, "workflow patch conflicts with pinned candidate"),
        (test_fix, compatible_fix, "test patch conflicts with pinned candidate"),
    )
    assert "MINOR = 8" in git(tmp_path, "show", f"{result.tree}:src/version.py")
    assert "PATCH = 0" in git(tmp_path, "show", f"{result.tree}:src/version.py")
    assert git(tmp_path, "show", f"{result.tree}:tests/test_repair_regression.py").startswith("def test_repair_regression")
    assert git(tmp_path, "ls-tree", "--name-only", result.tree).splitlines() == ["portal-security.yml", "src", "tests"]
    assert git(tmp_path, "show", f"{result.tree}:portal-security.yml") == "mode: snapshot"
    assert git(tmp_path, "show", f"{result.tree}:tests/test_portal_link_clarity.py") == "# snapshot preimage"
    assert git(tmp_path, "rev-parse", "HEAD") == before_head == develop
    assert git(tmp_path, "show-ref") == before_refs


def test_repair_series_conflict_without_reviewed_disposition_preserves_candidate_state(tmp_path):
    candidate, workflow_fix, test_fix, compatible_fix, develop = _blocker_repair_history(
        tmp_path, dispositions=False)
    repairs = (
        (workflow_fix, frozenset({"portal-security.yml"})),
        (test_fix, frozenset({"tests/test_portal_link_clarity.py"})),
        (compatible_fix, frozenset({"tests/test_repair_regression.py"})),
    )
    before_head = git(tmp_path, "rev-parse", "HEAD")
    before_tree = git(tmp_path, "write-tree")
    before_refs = git(tmp_path, "show-ref")
    with pytest.raises(CandidateError, match="stale preimages"):
        repair_tree_series(tmp_path, candidate, repairs, develop, blocker=7500)
    assert git(tmp_path, "rev-parse", "HEAD") == before_head
    assert git(tmp_path, "write-tree") == before_tree
    assert git(tmp_path, "show-ref") == before_refs


def test_repair_series_refuses_wrong_blocker_and_nonlater_replacement(tmp_path):
    candidate, workflow_fix, test_fix, compatible_fix, develop = _blocker_repair_history(tmp_path, chain=True)
    repairs = (
        (workflow_fix, frozenset({"portal-security.yml"})),
        (test_fix, frozenset({"tests/test_portal_link_clarity.py"})),
        (compatible_fix, frozenset({"tests/test_repair_regression.py"})),
    )
    with pytest.raises(CandidateError, match="full immutable candidate"):
        repair_tree_series(tmp_path, candidate[:12], repairs, develop, blocker=7500)
    with pytest.raises(CandidateError, match="does not reference the blocker"):
        repair_tree_series(tmp_path, candidate, repairs, develop, blocker=7501)
    wrong_scope = ((workflow_fix, frozenset({"not-portal-security.yml"})), *repairs[1:])
    with pytest.raises(CandidateError, match="declared paths"):
        repair_tree_series(tmp_path, candidate, wrong_scope, develop, blocker=7500)
    with pytest.raises(CandidateError, match="not applied"):
        repair_tree_series(tmp_path, candidate, repairs, develop, blocker=7500)
    with pytest.raises(CandidateError, match="integrated source order"):
        repair_tree_series(tmp_path, candidate, (repairs[1], repairs[0], repairs[2]), develop,
                           blocker=7500)


def test_repair_series_refuses_nonstamp_version_changes(tmp_path):
    repo = tmp_path / "bad"
    repo.mkdir()
    candidate, workflow_fix, test_fix, compatible_fix, develop = _blocker_repair_history(
        repo, bad_version=True)
    repairs = (
        (workflow_fix, frozenset({"portal-security.yml"})),
        (test_fix, frozenset({"tests/test_portal_link_clarity.py"})),
        (compatible_fix, frozenset({"tests/test_repair_regression.py"})),
    )
    with pytest.raises(CandidateError, match="non-stamp version"):
        repair_tree_series(repo, candidate, repairs, develop, blocker=7500)


def test_repair_series_ignores_superseded_sources_already_in_pinned_base(tmp_path):
    candidate, workflow_fix, test_fix, compatible_fix, develop = _blocker_repair_history(tmp_path)
    git(tmp_path, "checkout", "-qb", "new-snapshot", test_fix)
    (tmp_path / "src/version.py").write_text(
        'MAJOR = 2\nMINOR = 8\nPATCH = 0\nBUILD_ALLOCATION = "' + "5" * 40 + '"\n')
    git(tmp_path, "add", "src/version.py")
    git(tmp_path, "commit", "-qm", "pin later 2.8 snapshot")
    candidate = git(tmp_path, "rev-parse", "HEAD")

    result = repair_tree_series(
        tmp_path, candidate,
        ((compatible_fix, frozenset({"tests/test_repair_regression.py"})),),
        develop, blocker=7500)

    assert result.applied == (compatible_fix,)
    assert result.dispositions == ()
    assert "MINOR = 8" in git(tmp_path, "show", f"{result.tree}:src/version.py")
    assert git(tmp_path, "show", f"{result.tree}:tests/test_repair_regression.py").startswith(
        "def test_repair_regression")
    assert workflow_fix in git(tmp_path, "rev-list", candidate)
    assert test_fix in git(tmp_path, "rev-list", candidate)
