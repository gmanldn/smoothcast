"""#5618: real-git proof that prepare() chains a second candidate on top of the first."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q  # noqa: E402
from check_pr_identity import validate  # noqa: E402

VERSION = "src/version.py"
START_PATCH = 5


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _patch(sha):
    return int(re.search(r"^PATCH = (\d+)$", _git(".", "show", f"{sha}:{VERSION}"), re.M).group(1))


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    """develop at PATCH 5 plus two independent ticket sources, both branched from develop."""
    r = tmp_path / "r"
    (r / "src").mkdir(parents=True)
    _git(r, "init", "-q", "-b", "develop")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "T")
    (r / VERSION).write_text(f"MAJOR = 2\nMINOR = 7\nPATCH = {START_PATCH}\n")
    (r / "a.py").write_text("a = 0\n")
    (r / "b.py").write_text("b = 0\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "root")
    base = _git(r, "rev-parse", "HEAD")
    heads = []
    for name in ("a", "b"):
        _git(r, "checkout", "-q", "-b", f"ticket-{name}", base)
        (r / f"{name}.py").write_text(f"{name} = 1\n")
        _git(r, "commit", "-qam", f"ticket {name}")
        heads.append(_git(r, "rev-parse", "HEAD"))
    _git(r, "checkout", "-q", "develop")
    monkeypatch.chdir(r)
    return base, heads[0], heads[1]


def test_chained_candidate_takes_next_patch_and_validates(fixture):
    base, head_a, head_b = fixture
    cand_a = q.prepare(base, head_a, "sc/issue-1-a")
    assert _patch(cand_a) == START_PATCH + 1
    # Chain: the younger ticket is prepared against candidate A as if A were develop.
    cand_b = q.prepare(cand_a, head_b, "sc/issue-2-b")
    assert _patch(cand_b) == START_PATCH + 2
    validate(cand_a, cand_b, "sc/issue-2-b")
    # The chain carries both tickets' source and A's allocation.
    assert _git(".", "show", f"{cand_b}:a.py") == "a = 1"
    assert _git(".", "show", f"{cand_b}:b.py") == "b = 1"
    assert _git(".", "merge-base", "--is-ancestor", cand_a, cand_b) == ""


def test_source_merge_base_batches_checks(fixture, monkeypatch):
    base, head, _ = fixture
    calls = []
    real_git = q.git

    def git(*args, **kwargs):
        calls.append(args)
        return real_git(*args, **kwargs)

    monkeypatch.setattr(q, "git", git)
    assert q.source_merge_base(base, head) == base
    assert [args[0] for args in calls] == ["merge-base", "log", "diff"]
    assert calls[1][-2:] == (VERSION, "CHANGELOG.md")
    assert calls[2][-2:] == (VERSION, "CHANGELOG.md")


@pytest.mark.parametrize("path", [VERSION, "CHANGELOG.md"])
@pytest.mark.parametrize("revert", [False, True])
def test_source_merge_base_rejects_metadata_history(fixture, path, revert):
    base, head, _ = fixture
    _git(".", "checkout", "-q", "--detach", head)
    p = Path(path)
    p.write_text("forbidden metadata edit\n", encoding="utf-8")
    _git(".", "add", path)
    _git(".", "commit", "-qm", "metadata edit")
    if revert:
        _git(".", "revert", "--no-edit", "HEAD")
    with pytest.raises(q.Refused, match="source history changes generated metadata"):
        q.source_merge_base(base, _git(".", "rev-parse", "HEAD"))


@pytest.mark.parametrize("path", [VERSION, "CHANGELOG.md"])
def test_source_merge_base_rejects_merge_only_metadata_edit(fixture, path):
    base, head_a, head_b = fixture
    _git(".", "checkout", "-q", "--detach", head_a)
    _git(".", "merge", "--no-ff", "--no-commit", head_b)
    Path(path).write_text("forbidden merge-only edit\n", encoding="utf-8")
    _git(".", "add", path)
    _git(".", "commit", "-qm", "merge-only edit")
    with pytest.raises(q.Refused, match="source tree changes generated metadata"):
        q.source_merge_base(base, _git(".", "rev-parse", "HEAD"))


def test_source_merge_base_refuses_integrated_source(fixture):
    base, head, _ = fixture
    with pytest.raises(q.Refused, match="already integrated"):
        q.source_merge_base(head, base)
    with pytest.raises(q.Refused, match="already integrated"):
        q.source_merge_base(base, base)


def test_source_merge_base_preserves_divergent_common_ancestor(fixture):
    base, head_a, head_b = fixture
    assert q.source_merge_base(head_a, head_b) == base


@pytest.mark.parametrize("raw", ["", "invalid", "a" * 40 + "\n" + "b" * 40])
def test_source_merge_base_refuses_malformed_identity(monkeypatch, raw):
    def git(*args):
        assert args[0] == "merge-base"
        return raw

    monkeypatch.setattr(q, "git", git)
    with pytest.raises(q.Refused, match="immutable SHA"):
        q.source_merge_base("a" * 40, "b" * 40)


def test_divergent_exact_duplicate_source_is_proven_without_patch(fixture):
    root, source, _ = fixture
    _git(".", "checkout", "-q", "develop")
    Path("a.py").write_text("a = 1\n")
    Path("b.py").write_text("b = 2\n")
    _git(".", "commit", "-qam", "independent equivalent delivery and unrelated work")
    base = _git(".", "rev-parse", "HEAD")
    assert q.equivalent_source_delta(root, base, source)
    with pytest.raises(q.EquivalentSource, match="exact nonempty source object delta"):
        q.prepare(base, source, "sc/issue-1-a")


def test_modified_or_reverted_path_is_not_duplicate_equivalence(fixture):
    root, source, _ = fixture
    _git(".", "checkout", "-q", "develop")
    Path("a.py").write_text("a = 2\n")
    _git(".", "commit", "-qam", "different implementation")
    base = _git(".", "rev-parse", "HEAD")
    assert not q.equivalent_source_delta(root, base, source)
    _git(".", "revert", "--no-edit", "HEAD")
    assert not q.equivalent_source_delta(root, _git(".", "rev-parse", "HEAD"), source)
    assert not q.equivalent_source_delta(root, base, root)


def test_raw_delta_requires_full_unambiguous_object_records():
    record = ":100644 100644 " + "a" * 40 + " " + "b" * 40 + " M"
    assert q.raw_delta(record + "\0a.py\0") == frozenset({(record, "a.py")})
    assert q.raw_delta("") == frozenset()
    assert q.raw_delta(record + "\0a.py") is None
    assert q.raw_delta(record + "\0src/version.py\0") is None
    assert q.raw_delta(record + "\0a.py\0" + record + "\0a.py\0") is None
    assert q.raw_delta(record.replace(" M", " R100") + "\0a.py\0b.py\0") is None


def test_proven_duplicate_is_parked_at_exact_head_without_mutation(monkeypatch):
    base, head = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "_parked", {})
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-1-a", "headRefOid": head})
    monkeypatch.setattr(q, "remembered_conflict", lambda *a: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *a: base)

    def duplicate(*args):
        raise q.EquivalentSource("exact proof")

    monkeypatch.setattr(q, "prepare", duplicate)
    monkeypatch.setattr(q, "git", lambda *a, **k: pytest.fail("unexpected mutation"))
    monkeypatch.setattr(q, "gh", lambda *a: pytest.fail("unexpected remote mutation"))
    with pytest.raises(q.EquivalentSource):
        q.integrate(7, True, "holder")
    assert q._parked[7] == (base, head, "exact proof")


def test_duplicate_receipt_survives_reload_and_replaces_only_its_pr(tmp_path, monkeypatch):
    path = tmp_path / q.DUPLICATES_NAME
    monkeypatch.setattr(q.time, "time", lambda: 123)
    q.remember_duplicate(7, "sc/issue-1-a", "a" * 40, "b" * 40, path=path)
    q.remember_duplicate(8, "sc/issue-2-b", "c" * 40, "b" * 40, path=path)
    assert q.conflicts_load(path)["7"] == {
        "branch": "sc/issue-1-a", "head": "a" * 40, "base": "b" * 40, "observed": 123}
    q.remember_duplicate(7, "sc/issue-1-a", "d" * 40, "e" * 40, path=path)
    assert q.conflicts_load(path)["7"]["head"] == "d" * 40
    assert q.conflicts_load(path)["8"]["head"] == "c" * 40
    assert not list(tmp_path.glob("*.tmp"))


BRANCH = "sc/issue-1-a"


def _pushed_with_coordinator_patch(tmp_path):
    """A ticket branch whose remote head is the coordinator's exact PATCH commit; develop has since moved on."""
    remote = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    _git(".", "remote", "add", "origin", str(remote))
    Path("CHANGELOG.md").write_text("journal\n")
    _git(".", "add", "CHANGELOG.md")
    _git(".", "commit", "-qm", "develop has a journal")
    base = _git(".", "rev-parse", "HEAD")
    _git(".", "checkout", "-q", "-b", BRANCH)
    Path("a.py").write_text("a = 1\n")
    _git(".", "commit", "-qam", "ticket a")
    patch = q.prepare(base, _git(".", "rev-parse", "HEAD"), BRANCH)
    _git(".", "reset", "-q", "--hard", patch)
    _git(".", "checkout", "-q", "develop")
    Path("b.py").write_text("b = 9\n")
    Path(VERSION).write_text(f"MAJOR = 2\nMINOR = 7\nPATCH = {START_PATCH + 3}\n")
    _git(".", "commit", "-qam", "develop moves on")
    newer = _git(".", "rev-parse", "HEAD")
    _git(".", "checkout", "-q", BRANCH)
    _git(".", "push", "-q", "origin", "develop", BRANCH)
    return base, patch, newer


def _refusal(base):
    with pytest.raises(q.SourceRefused) as refused:
        q.source_merge_base(base, _git(".", "rev-parse", "HEAD"))
    return str(refused.value)


def _commit_fix(*, restore_from=None):
    Path("a.py").write_text("a = 2\n")
    if restore_from:
        _git(".", "checkout", restore_from, "--", VERSION)
    _git(".", "commit", "-qam", "fix the red check")
    return _git(".", "rev-parse", "HEAD")


def test_a_restoring_commit_is_named_and_neither_a_later_commit_nor_a_merge_clears_it(fixture, tmp_path):
    base, _patch_commit, newer = _pushed_with_coordinator_patch(tmp_path)
    culprit = _commit_fix(restore_from=base)
    assert not _git(".", "diff", "--name-only", base, "HEAD", "--", VERSION)   # the net diff is clean
    why = _refusal(base)
    assert why.startswith("source history changes generated metadata: version or changelog.")
    assert f"First offending commit: {culprit[:12]} ({VERSION})." in why
    Path("CHANGELOG.md").write_text("edited\n")
    _git(".", "commit", "-qam", "journal edit")
    _git(".", "revert", "--no-edit", "HEAD")
    assert _refusal(base) == why   # still the first one, not the newest
    _git(".", "merge", "-q", "--no-edit", newer)
    assert _refusal(newer) == why


def test_an_unlanded_patch_is_named_and_only_a_merge_commit_may_take_develops_copy(fixture, tmp_path):
    base, patch, newer = _pushed_with_coordinator_patch(tmp_path)
    fix = _commit_fix()
    why = _refusal(base)
    assert why.startswith("source tree changes generated metadata: version or changelog.")
    assert f"{VERSION} differs from develop, last set by {patch[:12]}." in why
    merged = subprocess.run(["git", "merge", "--no-edit", newer], capture_output=True)
    assert merged.returncode   # both sides changed the version file
    _git(".", "checkout", newer, "--", VERSION)
    _git(".", "commit", "-q", "--no-edit")
    assert q.source_merge_base(newer, _git(".", "rev-parse", "HEAD")) == newer
    _git(".", "reset", "-q", "--hard", fix)
    _git(".", "checkout", base, "--", VERSION)
    _git(".", "commit", "-qm", "restore it on its own")
    assert _refusal(base).startswith("source history changes generated metadata")


@pytest.mark.skipif(sys.platform == "win32", reason="the printed steps are POSIX shell")
@pytest.mark.parametrize("restore", [True, False])
def test_the_steps_told_to_the_author_clear_the_refusal_and_keep_everyones_work(fixture, tmp_path, restore):
    import hold_ledger

    base, _patch_commit, newer = _pushed_with_coordinator_patch(tmp_path)
    head = _commit_fix(restore_from=base if restore else None)
    _git(".", "push", "-q", "origin", BRANCH)
    body = hold_ledger.owner_comment(5, {"head": head, "count": 1, "reason": _refusal(newer)}, BRANCH)
    assert "Never force-push" not in body and "agent.py start 1 " in body
    steps = [line for line in body.split("```sh\n")[1].split("\n```")[0].splitlines()
             if not line.startswith("python3 scripts/agent.py")]
    script = "\n".join(steps).replace("<concrete result>", "red check").replace("<ticket>", "1")
    subprocess.run(["bash", "-e", "-c", script], check=True, capture_output=True)

    rebuilt = _git(".", "rev-parse", "HEAD")
    assert _git(".", "ls-remote", "origin", BRANCH).split()[0] == rebuilt != head
    assert _git(".", "diff", "--name-only", base, rebuilt) == "a.py"
    candidate = q.prepare(newer, rebuilt, BRANCH)
    assert _git(".", "show", f"{candidate}:a.py") == "a = 2"
    assert _git(".", "show", f"{candidate}:b.py") == "b = 9"   # develop's newer work survives
    assert _patch(candidate) == START_PATCH + 4


def test_metadata_changed_only_inside_a_merge_commit_names_that_merge(fixture, tmp_path):
    _base, _patch_commit, newer = _pushed_with_coordinator_patch(tmp_path)
    _git(".", "reset", "-q", "--hard", "HEAD^")   # the ticket's source, without the coordinator's PATCH
    _git(".", "merge", "-q", "--no-commit", "--no-ff", newer)
    Path(VERSION).write_text("MAJOR = 2\nMINOR = 7\nPATCH = 999\n")
    _git(".", "add", VERSION)
    _git(".", "commit", "-qm", "merge develop with a version of my own")
    why = _refusal(newer)
    assert why.startswith("source tree changes generated metadata: version or changelog.")
    assert f"{VERSION} differs from develop, last set by {_git('.', 'rev-parse', 'HEAD')[:12]}." in why


def test_coordinator_absorbs_carried_patch_without_touching_source_branch(fixture, tmp_path):
    base, patch, newer = _pushed_with_coordinator_patch(tmp_path)
    fixed = _commit_fix()
    common, blob = q.source_merge_plan(newer, fixed, repair=True)
    assert common == base and blob == _git(".", "rev-parse", f"{newer}:{VERSION}")
    assert q.published_allocation(patch)
    candidate = q.prepare(newer, fixed, BRANCH)
    assert _git(".", "rev-parse", "HEAD") == fixed
    assert _git(".", "rev-parse", candidate + "^^1") == newer
    assert _git(".", "rev-parse", candidate + "^^2") == fixed
    assert _git(".", "rev-parse", f"{candidate}^:{VERSION}") == blob
    assert _git(".", "show", f"{candidate}:a.py") == "a = 2"
    assert _git(".", "show", f"{candidate}:b.py") == "b = 9"
    assert _patch(candidate) == START_PATCH + 4
    validate(newer, candidate, BRANCH)
    assert q.prepare(newer, candidate, BRANCH) == candidate


def test_equal_patch_different_source_binding_uses_develop_blob(fixture, tmp_path):
    base, old_patch, _ = _pushed_with_coordinator_patch(tmp_path)
    fixed = _commit_fix()
    _git(".", "checkout", "-q", "--detach", base)
    Path("b.py").write_text("b = 7\n")
    _git(".", "commit", "-qam", "independent ticket")
    other = q.prepare(base, _git(".", "rev-parse", "HEAD"), "sc/issue-2-b")
    assert _patch(old_patch) == _patch(other)
    assert _git(".", "rev-parse", f"{old_patch}:{VERSION}") != _git(".", "rev-parse", f"{other}:{VERSION}")
    candidate = q.prepare(other, fixed, BRANCH)
    assert _git(".", "rev-parse", f"{candidate}^:{VERSION}") == _git(".", "rev-parse", f"{other}:{VERSION}")
    assert _git(".", "show", f"{candidate}:a.py") == "a = 2"
    assert _git(".", "show", f"{candidate}:b.py") == "b = 7"
    assert _patch(candidate) == START_PATCH + 2
    validate(other, candidate, BRANCH)


def test_normalisation_never_discards_a_real_source_conflict(fixture, tmp_path):
    _, _, newer = _pushed_with_coordinator_patch(tmp_path)
    fixed = _commit_fix()
    _git(".", "checkout", "-q", "--detach", newer)
    Path("a.py").write_text("a = 99\n")
    _git(".", "commit", "-qam", "conflicting develop source")
    divergent = _git(".", "rev-parse", "HEAD")
    with pytest.raises(q.Conflict) as blocked:
        q.prepare(divergent, fixed, BRANCH)
    assert blocked.value.paths == ["a.py"]
    assert _git(".", "show", f"{fixed}:a.py") == "a = 2"
    assert _git(".", "show", f"{divergent}:a.py") == "a = 99"


@pytest.mark.parametrize("tamper", ["bytes", "mode", "binding"])
def test_forged_allocation_never_qualifies_for_normalisation(fixture, tmp_path, tamper):
    _, patch, newer = _pushed_with_coordinator_patch(tmp_path)
    _git(".", "reset", "-q", "--hard", patch + "^")
    original = subprocess.check_output(["git", "show", f"{patch}:{VERSION}"])
    Path(VERSION).write_bytes(original + b"\n" if tamper == "bytes" else original)
    if tamper == "binding":
        Path(VERSION).write_bytes(re.sub(rb'BUILD_ALLOCATION = "[0-9a-f]+"',
                                         b'BUILD_ALLOCATION = "' + b"f" * 40 + b'"', original))
    _git(".", "add", VERSION)
    if tamper == "mode":
        _git(".", "update-index", "--chmod=+x", VERSION)
    _git(".", "commit", "-qm", q.SUBJECT)
    forged = _git(".", "rev-parse", "HEAD")
    assert not q.published_allocation(forged)
    fixed = _commit_fix()
    with pytest.raises(q.SourceRefused, match="source history changes generated metadata"):
        q.prepare(newer, fixed, BRANCH)


def test_ahead_of_develop_allocation_remains_held_not_regressed(fixture, tmp_path):
    base, _, _ = _pushed_with_coordinator_patch(tmp_path)
    fixed = _commit_fix()
    with pytest.raises(q.SourceRefused, match="source tree changes generated metadata"):
        q.prepare(base, fixed, BRANCH)
    assert _patch(fixed) == START_PATCH + 1


def test_normalisation_does_not_excuse_old_regressing_merge(fixture):
    from check_version_history import VersionHistoryError

    base, head_a, head_b = fixture
    first = q.prepare(base, head_a, "sc/issue-1-a")
    higher = q.prepare(first, head_b, "sc/issue-2-b")
    _git(".", "checkout", "-q", "--detach", first)
    _git(".", "merge", "--no-commit", "--no-ff", higher)
    _git(".", "checkout", first, "--", VERSION)
    _git(".", "commit", "-qm", "regressing private merge")
    bad = _git(".", "rev-parse", "HEAD")

    _git(".", "checkout", "-q", "--detach", base)
    Path("c.py").write_text("c = 1\n")
    _git(".", "add", "c.py")
    _git(".", "commit", "-qm", "independent source")
    current = q.prepare(base, _git(".", "rev-parse", "HEAD"), "sc/issue-3-c")
    assert q.source_merge_plan(current, bad, repair=True)[1] is not None
    with pytest.raises(VersionHistoryError, match="highest merged version"):
        q.prepare(current, bad, "sc/issue-1-a")
