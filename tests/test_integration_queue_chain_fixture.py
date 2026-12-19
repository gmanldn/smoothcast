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
