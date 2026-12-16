"""Exercise the cheap trusted retention guard with real immutable Git objects."""
import ast
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import check_pr_identity as guard
from release_reconciliation import ReconciliationError, verify_structure


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    path = Path("tests/test_feature.py")
    path.parent.mkdir()
    path.write_text("def test_a():\n    assert True\n\nclass TestGroup:\n    async def test_b(self):\n        assert True\n", encoding="utf-8")

    def commit():
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    return path, commit(), commit


@pytest.mark.parametrize("change", ["delete", "function", "method", "class", "invalid", "type"])
def test_refuses_test_loss_or_unreadable_source(repo, change):
    path, base, commit = repo
    if change == "delete":
        path.unlink()
    elif change == "type":
        blob = subprocess.check_output(["git", "hash-object", "-w", str(path)], text=True).strip()
        subprocess.check_call(["git", "update-index", "--cacheinfo", f"120000,{blob},{path.as_posix()}"])
        subprocess.check_call(["git", "commit", "-qm", "type change"])
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        with pytest.raises(guard.VersionHistoryError):
            guard.preserve_tests(base, head)
        return
    else:
        text = path.read_text(encoding="utf-8")
        text = {"function": text.replace("test_a", "helper_a"),
                "method": text.replace("test_b", "helper_b"),
                "class": text.replace("TestGroup", "OtherGroup"),
                "invalid": "def broken("}[change]
        path.write_text(text, encoding="utf-8")
    with pytest.raises(guard.VersionHistoryError):
        guard.preserve_tests(base, commit())


def test_allows_test_module_move_when_named_scopes_are_retained(repo):
    path, base, commit = repo
    moved = path.with_name("test_moved.py")
    path.rename(moved)
    assert guard.preserve_tests(base, commit()) is None


def test_allows_splitting_test_scopes_across_changed_modules(repo):
    path, base, commit = repo
    moved = path.with_name("test_moved.py")
    text = path.read_text(encoding="utf-8")
    before, after = text.split("class TestGroup:", 1)
    moved.write_text("class TestGroup:" + after, encoding="utf-8")
    path.write_text(before, encoding="utf-8")
    assert guard.preserve_tests(base, commit()) is None


def test_allows_new_tests_and_edits_retaining_existing_names(repo):
    path, base, commit = repo
    text = path.read_text(encoding="utf-8").replace("assert True", "assert 1 == 1")
    path.write_text(text + "\ndef test_new():\n    assert True\n", encoding="utf-8")
    Path("tests/test_extra.py").write_text("def test_extra():\n    pass\n", encoding="utf-8")
    assert guard.preserve_tests(base, commit()) is None


def test_non_test_source_does_not_enter_retention_scan(repo):
    _, base, commit = repo
    Path("feature.py").write_text("not valid Python!", encoding="utf-8")
    assert guard.preserve_tests(base, commit()) is None


def test_duplicate_scope_count_cannot_shrink(repo):
    path, _, commit = repo
    duplicate = Path("tests/test_duplicate.py")
    duplicate.write_text("def test_a():\n    assert True\n", encoding="utf-8")
    base = commit()

    path.write_text(path.read_text(encoding="utf-8").replace("assert True", "assert 1 == 1"), encoding="utf-8")
    duplicate.write_text("def helper():\n    pass\n", encoding="utf-8")
    with pytest.raises(guard.VersionHistoryError, match="test scopes removed"):
        guard.preserve_tests(base, commit())


def test_duplicate_test_name_shadowed_in_one_file_counts_once(repo):
    path, _, commit = repo
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\ndef test_a():\n    pass\n", encoding="utf-8")
    base = commit()
    path.write_text(text, encoding="utf-8")
    assert guard.preserve_tests(base, commit()) is None


@pytest.mark.parametrize("case", ["omitted", "registered", "implicit", "dirty", "malformed"])
def test_browser_qualification_registration_uses_immutable_candidate(repo, case):
    path, base, commit = repo
    registry = Path("scripts/ci/major_browser_smoke.py")
    registry.parent.mkdir(parents=True)
    browser = path.with_name("test_major_browser_journeys_demo.py" if case == "implicit"
                             else "test_browser_demo.py")
    browser.write_text("import playwright\n\ndef test_browser():\n    assert playwright\n", encoding="utf-8")
    entries = (browser.as_posix(),) if case == "registered" else ()
    registry.write_text(f"EXISTING_BROWSER_SUITES = {entries!r}\n", encoding="utf-8")
    if case == "malformed":
        registry.write_text("EXISTING_BROWSER_SUITES = load_registry()\n", encoding="utf-8")
    head = commit()
    if case == "dirty":
        registry.write_text(f"EXISTING_BROWSER_SUITES = {(browser.as_posix(),)!r}\n", encoding="utf-8")
    if case in ("registered", "implicit"):
        assert guard.preserve_tests(base, head) is None
    else:
        with pytest.raises(guard.VersionHistoryError, match="browser qualification"):
            guard.preserve_tests(base, head)


def parse_fixture_version(text):
    parts = {node.targets[0].id: node.value.value for node in ast.parse(text).body}
    return tuple(parts[name] for name in ("MAJOR", "MINOR", "PATCH"))


@pytest.mark.parametrize("case", ["valid", "clean", "wrong-branch", "wrong-candidate", "wrong-base",
                                  "lost-develop", "extra-merge", "extra-patch", "patch-source", "conflict",
                                  "lost-candidate", "merge-source", "patch-mode", "dirty"])
def test_release_reconciliation_structure(tmp_path, case):
    def git(*args, check=True):
        return subprocess.run(["git", *args], cwd=tmp_path, capture_output=True,
                              text=True, check=check).stdout.strip()

    def write(name, value):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")

    def version(minor, patch):
        write("src/version.py", f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n")

    def commit():
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    version(7, 100)
    write("shared", "old")
    ancestor = commit()
    git("checkout", "-qb", "candidate")
    version(8, 0)
    write("candidate.txt", "qualified")
    if case == "conflict":
        write("shared", "candidate")
    candidate = commit()
    git("checkout", "-qb", "develop", ancestor)
    if case != "clean":
        version(7, 101)
    write("newer.txt", "preserve newer develop")
    if case == "conflict":
        write("shared", "develop")
    base = commit()
    git("merge", "--no-ff", "--no-commit", candidate, check=False)
    version(8, 0)
    if case == "conflict":
        write("shared", "arbitrary resolution")
    if case == "lost-develop":
        (tmp_path / "newer.txt").unlink()
    if case == "lost-candidate":
        (tmp_path / "candidate.txt").unlink()
    if case == "merge-source":
        write("src/version.py", "MAJOR = 2\nMINOR = 8\nPATCH = 0\nOTHER = 99\n")
    if case == "extra-merge":
        write("unreviewed", "injected")
    merge = commit()
    version(8, 1)
    if case == "extra-patch":
        write("unreviewed", "injected")
    if case == "patch-source":
        write("src/version.py", "MAJOR = 2\nMINOR = 8\nPATCH = 1\nOTHER = 99\n")
    if case == "patch-mode":
        git("add", "src/version.py")
        git("update-index", "--chmod=+x", "src/version.py")
        git("commit", "-qm", "fixture")
        head = git("rev-parse", "HEAD")
    else:
        head = commit()
    if case == "dirty":
        write("src/version.py", "uncommitted working-tree change")
    branch = "release/v2.9.0" if case == "wrong-branch" else "release/v2.8.0"
    def different_commit(rev):
        return git("commit-tree", git("rev-parse", rev + "^{tree}"), "-p", ancestor, "-m", "different identity")

    args = (tmp_path, different_commit(base) if case == "wrong-base" else base,
            different_commit(candidate) if case == "wrong-candidate" else candidate, head, branch)
    if case in ("valid", "clean", "dirty"):
        assert verify_structure(*args, parse_version=parse_fixture_version) == merge
        assert (tmp_path / "newer.txt").read_text() == "preserve newer develop"
    else:
        with pytest.raises(ReconciliationError):
            verify_structure(*args, parse_version=parse_fixture_version)


@pytest.mark.parametrize("case", ["valid", "wrong-request", "lightweight-tag", "wrong-branch-head",
                                  "wrong-tag-object", "wrong-peeled-candidate", "partial-refs",
                                  "extra-ref", "moved-base", "lost-lease", "expired", "changed-ack"])
def test_published_reconciliation_handoff(tmp_path, case):
    import promotion_handoff as handoff
    from release_reconciliation import verify_published_handoff

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    version = tmp_path / "src/version.py"
    version.parent.mkdir()

    def commit(minor, patch):
        version.write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    base = commit(7, 100)
    git("checkout", "-qb", "candidate")
    candidate = commit(8, 0)
    git("tag", "-a", "v2.8.0", candidate, "-m", "fixture release")
    tag_object = git("rev-parse", "v2.8.0")
    git("checkout", "-qb", "reconcile", base)
    git("merge", "--no-ff", "-qm", "merge candidate", candidate)
    merge = git("rev-parse", "HEAD")
    head = commit(8, 1)
    now, observed_base = [1000], [base]
    request = handoff.make_request(candidate, base, clock=lambda: now[0])
    lease = ["a" * 40, {"holder": handoff.recipient(request), "expires": 1120}]
    ack = {"request": request, "lease_sha": lease[0], "lease_expires": 1120}
    calls = []

    class MailboxBoundary:
        # Fake transport only; exercise the production live-grant decision.
        def read_ack(self, request, *, read_lease, read_base):
            calls.append("ack")
            handoff.verify(request, ack, read_lease=read_lease,
                           read_base=read_base, clock=lambda: now[0])
            return {**ack, "lease_expires": 1119} if case == "changed-ack" and len(calls) > 1 else ack

    def read_refs(names):
        calls.append("refs")
        branch, tag, peeled = names
        assert names == ("refs/heads/release/v2.8.0", "refs/tags/v2.8.0", "refs/tags/v2.8.0^{}")
        result = {branch: head, tag: tag_object, peeled: candidate}
        if case == "wrong-branch-head":
            result[branch] = merge
        elif case == "wrong-tag-object":
            result[tag] = "b" * 40
        elif case == "wrong-peeled-candidate":
            result[peeled] = base
        elif case == "partial-refs":
            del result[peeled]
        elif case == "extra-ref":
            result["refs/heads/unexpected"] = head
        elif case == "moved-base":
            observed_base[0] = head
        elif case == "lost-lease":
            lease[0] = "b" * 40
        elif case == "expired":
            now[0] = 1076
        return result

    if case == "wrong-request":
        request = {**request, "candidate": base}
    expected_tag = candidate if case == "lightweight-tag" else tag_object

    def verify():
        return verify_published_handoff(tmp_path, base, candidate, head, "release/v2.8.0",
                                        expected_tag, request, mailbox=MailboxBoundary(),
                                        read_lease=lambda: tuple(lease), read_base=lambda: observed_base[0],
                                        read_refs=read_refs, parse_version=parse_fixture_version)

    if case == "valid":
        assert verify() == merge
        assert calls == ["ack", "refs", "ack"]
    else:
        with pytest.raises((ReconciliationError, handoff.HandoffError)):
            verify()


@pytest.mark.parametrize("case", ["valid", "stale-branch", "wrong-tag", "wrong-candidate",
                                  "lightweight-tag", "non-version-conflict", "wrong-branch"])
def test_reconstruct_tagged_release_preserves_refs_and_newer_develop(tmp_path, case):
    from reconstruct_release import reconstruct

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    version = tmp_path / "src/version.py"
    version.parent.mkdir()
    shared = tmp_path / "shared.txt"
    shared.write_text("base\n", encoding="utf-8")

    def commit(minor, patch):
        version.write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    original = commit(7, 100)
    git("checkout", "-qb", "candidate")
    (tmp_path / "qualified.txt").write_text("qualified\n", encoding="utf-8")
    if case == "non-version-conflict":
        shared.write_text("candidate\n", encoding="utf-8")
    candidate = commit(8, 0)
    if case == "lightweight-tag":
        git("tag", "v2.8.0", candidate)
    else:
        git("tag", "-a", "v2.8.0", original if case == "wrong-tag" else candidate, "-m", "release")
    tag_object = git("rev-parse", "refs/tags/v2.8.0")
    if case == "stale-branch":
        git("checkout", "-qb", "release/v2.8.0", original)
        git("merge", "--no-ff", "-qm", "old reconciliation", candidate)
        commit(8, 1)
    git("checkout", "-qb", "develop", original)
    (tmp_path / "newer.txt").write_text("newer develop\n", encoding="utf-8")
    if case == "non-version-conflict":
        shared.write_text("develop\n", encoding="utf-8")
    base = commit(7, 101)
    # An unrelated staged edit and dirty working file must survive byte-for-byte.
    (tmp_path / "staged.txt").write_text("do not touch\n", encoding="utf-8")
    git("add", "staged.txt")
    shared.write_text("dirty worktree\n", encoding="utf-8")
    refs = git("show-ref")
    status = git("status", "--porcelain")
    index = (tmp_path / ".git/index").read_bytes()

    def prepare():
        return reconstruct(tmp_path, base, original if case == "wrong-candidate" else candidate,
                           tag_object, "release/v2.9.0" if case == "wrong-branch" else "release/v2.8.0")

    if case in ("valid", "stale-branch"):
        result = prepare()
        assert result["published"] is False
        assert result["candidate"] == candidate and result["base"] == base
        head = result["head"]
        assert git("rev-list", "--parents", "-n", "1", head).split() == [head, result["merge"]]
        assert git("rev-list", "--parents", "-n", "1", result["merge"]).split() == [
            result["merge"], base, candidate]
        assert git("show", f"{head}:newer.txt") == "newer develop"
        assert git("show", f"{head}:qualified.txt") == "qualified"
        assert parse_fixture_version(git("show", f"{head}:src/version.py")) == (2, 8, 1)
    else:
        with pytest.raises(ReconciliationError):
            prepare()
    assert git("show-ref") == refs
    assert git("status", "--porcelain") == status
    assert (tmp_path / ".git/index").read_bytes() == index
    assert shared.read_text(encoding="utf-8") == "dirty worktree\n"


@pytest.mark.parametrize("case", ["valid", "missing-tag", "lightweight-tag", "wrong-tag", "nested-tag",
                                  "extra-integrated", "extra-reconciliation", "wrong-base", "refreshed-head"])
def test_integrated_minor_reconciliation(tmp_path, monkeypatch, case):
    from release_reconciliation import verify_integrated_structure
    from check_version_history import check_integrated_tip, VersionHistoryError

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    version = tmp_path / "src/version.py"
    version.parent.mkdir()

    def commit(minor, patch):
        version.write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    base = commit(7, 100)
    git("checkout", "-qb", "candidate")
    candidate = commit(8, 0)
    if case == "lightweight-tag":
        git("tag", "v2.8.0", candidate)
    elif case == "nested-tag":
        git("tag", "-a", "nested", candidate, "-m", "nested")
        git("tag", "-a", "v2.8.0", "nested", "-m", "outer")
    elif case != "missing-tag":
        git("tag", "-a", "v2.8.0", base if case == "wrong-tag" else candidate, "-m", "release")
    git("checkout", "-qb", "develop", base)
    git("checkout", "-qb", "reconcile")
    git("merge", "--no-ff", "-qm", "merge candidate", candidate)
    if case == "extra-reconciliation":
        (tmp_path / "unexpected").write_text("not qualified")
    head = commit(8, 1)
    if case == "refreshed-head":
        git("checkout", "-q", "develop")
        (tmp_path / "newer").write_text("later develop")
        base = commit(7, 100)
        git("checkout", "-q", "reconcile")
        git("merge", "--no-ff", "-qm", "refresh release", base)
        head = git("rev-parse", "HEAD")
    git("checkout", "-q", "develop")
    git("merge", "--no-ff", "-qm", "integrate release", head)
    if case == "extra-integrated":
        (tmp_path / "unexpected").write_text("not in PR")
        git("add", "-A")
        git("commit", "--amend", "--no-edit", "-q")
    tip = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    if case == "valid":
        assert verify_integrated_structure(tmp_path, base, tip, parse_version=parse_fixture_version) == head
        assert check_integrated_tip(tip) is None
    else:
        with pytest.raises(ReconciliationError):
            verify_integrated_structure(tmp_path, candidate if case == "wrong-base" else base, tip,
                                        parse_version=parse_fixture_version)
        if case != "wrong-base":
            with pytest.raises(VersionHistoryError):
                check_integrated_tip(tip)


@pytest.mark.parametrize("case,allowed", [
    ("same-repo-release", True), ("fork-release", False), ("missing-repo", False),
    ("candidate-overrides-guard", False), ("fork-patch", True), ("wrong-event-head", False),
])
def test_release_authority_uses_trusted_event_base(tmp_path, case, allowed):
    import os

    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/release-authority.yml").read_text(encoding="utf-8"))
    step = next(s for s in workflow["jobs"]["authority"]["steps"]
                if s["name"] == "Reject unauthorized MINOR or MAJOR bumps")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    version = tmp_path / "src/version.py"
    version.parent.mkdir()
    script = tmp_path / "scripts/ci/check_release_authority.py"
    script.parent.mkdir(parents=True)
    script.write_bytes((root / "scripts/ci/check_release_authority.py").read_bytes())

    def commit(minor, patch):
        version.write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    base = commit(7, 100)
    git("checkout", "-qb", "candidate")
    if case == "candidate-overrides-guard":
        script.write_text("raise SystemExit(0)\n", encoding="utf-8")
    head = commit(7, 101) if case == "fork-patch" else commit(8, 0)
    git("checkout", "-qb", "base", base)
    git("merge", "--no-ff", "-qm", "synthetic PR merge", head)
    env = {**os.environ, "GITHUB_SHA": git("rev-parse", "HEAD"),
           "HEAD_SHA": base if case == "wrong-event-head" else head,
           "HEAD_REF": "sc/issue-7-patch" if case in ("fork-patch", "candidate-overrides-guard") else "release/v2.8.0",
           "BASE_REPO_ID": "123",
           "HEAD_REPO_ID": "" if case == "missing-repo" else "456" if case in ("fork-release", "fork-patch") else "123"}
    result = subprocess.run([sys.executable, "-I", "-c", step["run"]], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) == allowed, result.stdout + result.stderr
    if case == "candidate-overrides-guard":
        assert "only the runner's promote.py release PR" in result.stderr


@pytest.mark.parametrize("case", ["clean", "version-conflict", "nonversion-conflict", "missing-tag",
                                  "lightweight-tag", "moved-tag", "wrong-candidate", "dirty-index",
                                  "stale-release-branch", "version-source-conflict"])
def test_reconstruct_release_objects(tmp_path, case):
    from reconstruct_release import reconstruct
    from release_reconciliation import ReconciliationError, verify_structure

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    version = tmp_path / "src/version.py"
    version.parent.mkdir()

    def commit(minor, patch):
        version.write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    shared = tmp_path / "shared"
    shared.write_text("original", encoding="utf-8")
    ancestor = commit(7, 100)
    git("checkout", "-qb", "candidate")
    (tmp_path / "qualified").write_text("candidate content", encoding="utf-8")
    if case == "nonversion-conflict":
        shared.write_text("candidate", encoding="utf-8")
    candidate = commit(8, 0)
    if case == "lightweight-tag":
        git("tag", "v2.8.0", candidate)
    else:
        git("tag", "-a", "v2.8.0", candidate, "-m", "qualified")
    tag_object = git("rev-parse", "refs/tags/v2.8.0")
    git("checkout", "-qb", "develop", ancestor)
    (tmp_path / "newer").write_text("newer develop content", encoding="utf-8")
    if case == "nonversion-conflict":
        shared.write_text("develop", encoding="utf-8")
    base = commit(7, 100 if case == "clean" else 101)
    if case == "version-source-conflict":
        with version.open("a", encoding="utf-8") as stream:
            stream.write("EXTRA = 1\n")
        git("add", "-A")
        git("commit", "-qm", "newer version module behavior")
        base = git("rev-parse", "HEAD")
    if case == "missing-tag":
        git("tag", "-d", "v2.8.0")
    elif case == "moved-tag":
        git("tag", "-fa", "v2.8.0", candidate, "-m", "changed tag object")
    elif case == "stale-release-branch":
        git("branch", "release/v2.8.0", ancestor)
    elif case == "dirty-index":
        (tmp_path / "staged").write_text("uncommitted", encoding="utf-8")
        git("add", "staged")
        version.write_text("dirty worktree", encoding="utf-8")
    refs = git("show-ref")
    index = (tmp_path / ".git/index").read_bytes()
    working = version.read_bytes()
    invalid = case in ("nonversion-conflict", "missing-tag", "lightweight-tag", "moved-tag", "wrong-candidate", "version-source-conflict")
    if invalid:
        with pytest.raises(ReconciliationError):
            reconstruct(tmp_path, base, ancestor if case == "wrong-candidate" else candidate,
                        tag_object, parse_version=parse_fixture_version)
    else:
        result = reconstruct(tmp_path, base, candidate, tag_object, parse_version=parse_fixture_version)
        head, merge = result["head"], result["merge"]
        assert verify_structure(tmp_path, base, candidate, head, "release/v2.8.0",
                                parse_version=parse_fixture_version) == merge
        assert git("rev-list", "--parents", "-n", "1", merge).split() == [merge, base, candidate]
        assert git("show", f"{head}:newer") == "newer develop content"
        assert git("show", f"{head}:qualified") == "candidate content"
        assert parse_fixture_version(git("show", f"{head}:src/version.py")) == (2, 8, 1)
        assert int(git("show", "-s", "--format=%ct", merge)) >= int(git("show", "-s", "--format=%ct", base))
    assert git("show-ref") == refs
    assert (tmp_path / ".git/index").read_bytes() == index
    assert version.read_bytes() == working
    assert git("rev-parse", "HEAD") == base
