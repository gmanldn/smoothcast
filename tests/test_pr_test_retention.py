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
                                  "lightweight-tag", "non-version-conflict", "wrong-branch",
                                  "recovery", "wrong-recovery-base"])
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
    if case in ("stale-branch", "recovery"):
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

    branch = {"wrong-branch": "release/v2.9.0", "recovery": f"release/v2.8.0-reconcile-{base}",
              "wrong-recovery-base": f"release/v2.8.0-reconcile-{original}"}.get(case, "release/v2.8.0")

    def prepare():
        return reconstruct(tmp_path, base, original if case == "wrong-candidate" else candidate,
                           tag_object, branch)

    if case in ("valid", "stale-branch", "recovery"):
        result = prepare()
        assert result["published"] is False
        assert result["candidate"] == candidate and result["base"] == base
        assert result["branch"] == branch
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
    ("recovery", True), ("wrong-recovery-base", False), ("fork-recovery", False),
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
    head = commit(7, 101) if case == "fork-patch" else commit(8, int("recovery" in case))
    git("checkout", "-qb", "base", base)
    git("merge", "--no-ff", "-qm", "synthetic PR merge", head)
    env = {**os.environ, "GITHUB_SHA": git("rev-parse", "HEAD"),
           "HEAD_SHA": base if case == "wrong-event-head" else head,
           "HEAD_REF": "sc/issue-7-patch" if case in ("fork-patch", "candidate-overrides-guard") else "release/v2.8.0",
           "BASE_REPO_ID": "123",
           "HEAD_REPO_ID": "" if case == "missing-repo" else "456" if case in ("fork-release", "fork-patch") else "123"}
    if "recovery" in case:
        env["HEAD_REF"] += "-reconcile-" + (head if case == "wrong-recovery-base" else base)
        if case == "fork-recovery":
            env["HEAD_REPO_ID"] = "456"
    result = subprocess.run([sys.executable, "-I", "-c", step["run"]], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) == allowed, result.stdout + result.stderr
    if case == "candidate-overrides-guard":
        assert "only the runner's promote.py release PR" in result.stderr


@pytest.mark.parametrize("case", ["valid", "allocation", "source-conflict", "allocation-expression",
                                  "old-merge", "old-patch"])
def test_release_reconciliation_refuses_lost_version_code_and_old_timestamps(tmp_path, case):
    import os

    def git(*args, env=None, check=True):
        return subprocess.run(["git", *args], cwd=tmp_path, text=True, capture_output=True,
                              check=check, env=env).stdout.strip()

    def version(minor, patch, allocation=None, extra=""):
        source = f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n"
        if allocation:
            source += f"BUILD_ALLOCATION = {allocation}\n"
        (tmp_path / "src/version.py").write_text(source + extra, encoding="utf-8")

    def parse(text):
        parts = {node.targets[0].id: node.value.value for node in ast.parse(text).body
                 if isinstance(node, ast.Assign) and node.targets[0].id in ("MAJOR", "MINOR", "PATCH")}
        return tuple(parts[name] for name in ("MAJOR", "MINOR", "PATCH"))

    def commit(stamp=1800000000):
        git("add", "-A")
        env = dict(os.environ, GIT_AUTHOR_DATE=f"@{stamp} +0000", GIT_COMMITTER_DATE=f"@{stamp} +0000")
        git("commit", "-qm", "fixture", env=env)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    (tmp_path / "src").mkdir()
    version(7, 100)
    ancestor = commit()
    git("checkout", "-qb", "candidate")
    allocation = '"' + "a" * 40 + '"' if case in ("allocation", "allocation-expression") else None
    version(8, 0, allocation)
    candidate = commit()
    git("checkout", "-qb", "develop", ancestor)
    newer = '"' + "b" * 40 + '"' if case == "allocation" else "unexpected()" if case == "allocation-expression" else None
    version(7, 101, newer, "EXTRA = 1\n" if case == "source-conflict" else "")
    base = commit()
    git("merge", "--no-ff", "--no-commit", candidate, check=False)
    version(8, 0, allocation)
    merge = commit(1799999999 if case == "old-merge" else 1800000000)
    version(8, 1, allocation)
    head = commit(1799999999 if case == "old-patch" else 1800000000)
    if case in ("valid", "allocation"):
        assert verify_structure(tmp_path, base, candidate, head, "release/v2.8.0", parse_version=parse) == merge
    else:
        with pytest.raises(ReconciliationError):
            verify_structure(tmp_path, base, candidate, head, "release/v2.8.0", parse_version=parse)


@pytest.fixture
def minor_admission_repo(tmp_path, monkeypatch):
    import json
    import time

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)

    def git(*args, check=True, data=None):
        return subprocess.run(["git", *args], cwd=work, capture_output=True,
                              input=data, text=True, check=check).stdout.strip()

    def commit(minor, patch):
        Path("src/version.py").write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    Path("src").mkdir()
    # Commit the actual trusted guard at the base, for the workflow rehearsal.
    root = Path(__file__).resolve().parents[1]
    Path("scripts/ci").mkdir(parents=True)
    for name in ("check_pr_identity.py", "check_version_history.py", "ship_patch.py",
                 "release_admission.py", "release_reconciliation.py", "check_release_authority.py"):
        (Path("scripts/ci") / name).write_bytes((root / "scripts/ci" / name).read_bytes())
    ancestor = commit(7, 100)
    git("checkout", "-qb", "candidate")
    Path("qualified.txt").write_text("candidate", encoding="utf-8")
    candidate = commit(8, 0)
    git("tag", "-a", "v2.8.0", candidate, "-m", "fixture release")
    tag_object = git("rev-parse", "refs/tags/v2.8.0")
    git("checkout", "-qb", "develop", ancestor)
    Path("newer.txt").write_text("newer develop", encoding="utf-8")
    base = commit(7, 101)
    git("checkout", "-qb", "reconcile")
    git("merge", "--no-ff", "--no-commit", candidate, check=False)
    merge = commit(8, 0)
    head = commit(8, 1)
    now = int(time.time())
    nonce = "a" * 32
    lease = git("commit-tree", git("mktree", data=""), "-m",
                json.dumps({"holder": "promotion:" + nonce, "expires": now + 120}))
    remote = tmp_path / "origin.git"
    git("init", "-q", "--bare", str(remote))
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "origin", f"{base}:refs/heads/develop",
        f"{head}:refs/heads/release/v2.8.0", "refs/tags/v2.8.0", f"{lease}:refs/sc-integration/lease")
    receipt = {"schema": 1, "base": base, "head": head, "candidate": candidate,
               "tag_object": tag_object, "lease_sha": lease, "request_id": nonce,
               "issued": now, "deadline": now + 120, "lease_expires": now + 120,
               "qualification_sha256": "b" * 64}
    return git, receipt, merge, work


@pytest.mark.parametrize("case", [
    "valid", "missing", "bad-json", "duplicate", "wrong-base", "wrong-head",
    "wrong-candidate", "wrong-tag", "wrong-nonce", "missing-qualification",
    "expired", "remote-base", "remote-head", "remote-tag", "remote-lease",
    "wrong-branch", "injected-tree", "changed-during-verification", "lease-float",
    "expiry-during-verification",
])
def test_authenticated_minor_admission_uses_live_exact_refs(minor_admission_repo, monkeypatch, case):
    import json

    import release_admission as admission

    git, receipt, merge, work = minor_admission_repo
    base, head = receipt["base"], receipt["head"]
    branch = "release/v2.8.0"
    raw = None
    now = [receipt["issued"]]
    if case in {"wrong-base", "wrong-head", "wrong-candidate", "wrong-tag"}:
        key = {"wrong-base": "base", "wrong-head": "head", "wrong-candidate": "candidate",
               "wrong-tag": "tag_object"}[case]
        receipt[key] = "c" * 40
    elif case == "wrong-nonce":
        receipt["request_id"] = "d" * 32
    elif case == "missing-qualification":
        del receipt["qualification_sha256"]
    elif case == "expired":
        receipt["issued"] -= 120
        receipt["deadline"] -= 120
    elif case.startswith("remote-"):
        ref = {"remote-base": "refs/heads/develop", "remote-head": "refs/heads/release/v2.8.0",
               "remote-tag": "refs/tags/v2.8.0", "remote-lease": "refs/sc-integration/lease"}[case]
        git("push", "-q", "origin", f"+{merge}:{ref}")
    elif case == "wrong-branch":
        branch = "sc/issue-7-ticket"
    elif case == "injected-tree":
        Path("unreviewed").write_text("injected", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "--amend", "--no-edit")
        head = receipt["head"] = git("rev-parse", "HEAD")
        git("push", "-q", "origin", f"+{head}:refs/heads/release/v2.8.0")
    elif case == "lease-float":
        lease = git("commit-tree", git("mktree", data=""), "-m",
                    json.dumps({"holder": "promotion:" + receipt["request_id"],
                                "expires": float(receipt["lease_expires"])}))
        git("push", "-q", "origin", f"+{lease}:refs/sc-integration/lease")
        receipt["lease_sha"] = lease
    elif case in {"changed-during-verification", "expiry-during-verification"}:
        original = admission.verify_structure

        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            if case == "changed-during-verification":
                git("push", "-q", "origin", f"+{merge}:refs/sc-integration/lease")
            else:
                now[0] += 76
            return result

        monkeypatch.setattr(admission, "verify_structure", changed)
    if case != "missing":
        raw = json.dumps(receipt)
    if case == "bad-json":
        raw = "{"
    elif case == "duplicate":
        raw = raw[:-1] + ', "schema": 1}'
    if case == "valid":
        assert admission.verify_admission(work, base, head, branch, raw,
                                          parse_version=parse_fixture_version) == merge
        assert guard.validate(base, head, branch, release_authorization=raw) is None
        assert git("show", f"{head}:newer.txt") == "newer develop"
    elif case == "expiry-during-verification":
        with pytest.raises(ReconciliationError, match="insufficient live grant budget"):
            admission.verify_admission(work, base, head, branch, raw,
                                       parse_version=parse_fixture_version, clock=lambda: now[0])
    else:
        with pytest.raises((ReconciliationError, guard.VersionHistoryError)):
            guard.validate(base, head, branch, release_authorization=raw)


@pytest.mark.skipif(sys.platform == "win32", reason="hosted identity workflow runs on Ubuntu; Python gate cases remain portable")
@pytest.mark.parametrize("same_repo", [True, False])
@pytest.mark.parametrize("recovery", [False, True])
def test_hosted_identity_workflow_enforces_minor_authority(minor_admission_repo, same_repo, recovery):
    import json
    import os

    import yaml

    git, receipt, _merge, work = minor_admission_repo
    base, head = receipt["base"], receipt["head"]
    git("checkout", "-q", "--detach", base)
    git("merge", "--no-ff", "-qm", "synthetic PR merge", head)
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/pr-identity.yml").read_text(encoding="utf-8"))
    step = next(s for s in workflow["jobs"]["fresh-base"]["steps"]
                if s["name"] == "Validate the exact PR against the current develop base")
    branch = f"release/v2.8.0-reconcile-{base}" if recovery else "release/v2.8.0"
    if recovery:
        git("push", "-q", "origin", f"{head}:refs/heads/{branch}")
    env = dict(os.environ, EVENT="pull_request", BASE=base, HEAD=head, BRANCH=branch,
               QUEUE_HEAD="", BASE_REPO_ID="123", HEAD_REPO_ID="123" if same_repo else "456",
               SC_RELEASE_ADMISSION=json.dumps(receipt))
    result = subprocess.run(["bash", "-c", step["run"]], cwd=work, env=env,
                            capture_output=True, text=True, timeout=30)
    assert (result.returncode == 0) == same_repo, result.stdout + result.stderr


@pytest.mark.parametrize("case", ["valid", "wrong-base", "unpublished", "wrong-tag", "missing-attestation"])
def test_forward_only_release_recovery_preserves_published_branch(minor_admission_repo, case):
    import json

    git, receipt, merge, work = minor_admission_repo
    base, head = receipt["base"], receipt["head"]
    old_ref = "refs/heads/release/v2.8.0"
    tag_ref = "refs/tags/v2.8.0"
    old_branch = git("ls-remote", "origin", old_ref)
    old_tag = git("ls-remote", "origin", tag_ref, tag_ref + "^{}")
    branch = f"release/v2.8.0-reconcile-{base}"
    if case == "wrong-base":
        branch = f"release/v2.8.0-reconcile-{head}"
    elif case == "wrong-tag":
        branch = f"release/v2.9.0-reconcile-{base}"
    if case != "unpublished":
        git("push", "-q", "origin", f"{head}:refs/heads/{branch}")
    raw = None if case == "missing-attestation" else json.dumps(receipt)
    if case == "valid":
        assert verify_structure(work, base, receipt["candidate"], head, branch,
                                parse_version=parse_fixture_version) == merge
        assert guard.validate(base, head, branch, release_authorization=raw) is None
    else:
        with pytest.raises((ReconciliationError, guard.VersionHistoryError)):
            guard.validate(base, head, branch, release_authorization=raw)
    assert git("ls-remote", "origin", old_ref) == old_branch
    assert git("ls-remote", "origin", tag_ref, tag_ref + "^{}") == old_tag


def test_an_owner_approved_digest_retires_exactly_that_set_of_tests(repo, monkeypatch):
    path, base, commit = repo
    path.write_text("def test_kept():\n    assert True\n", encoding="utf-8")
    head = commit()
    monkeypatch.delenv(guard.RETIREMENT_ENV, raising=False)
    with pytest.raises(guard.TestRemoval) as refused:
        guard.preserve_tests(base, head)
    names = "TestGroup::test_b, test_a"
    token = guard.retirement_digest(names)
    assert str(refused.value) == (
        f"test scopes removed from changed test files (owner approval digest {token}): {names}")
    monkeypatch.setenv(guard.RETIREMENT_ENV, "0" * 64 + " " + token)
    guard.preserve_tests(base, head)                      # approved: admitted
    path.write_text("def test_other():\n    assert True\n", encoding="utf-8")
    with pytest.raises(guard.TestRemoval, match="test_kept"):   # a different removal is a different set
        guard.preserve_tests(head, commit())


@pytest.mark.parametrize("approved", ["*", "all", "abc", "0" * 63, "G" * 64])
def test_a_malformed_or_wildcard_approval_refuses_everything(repo, monkeypatch, approved):
    path, base, commit = repo
    path.write_text("def test_kept():\n    assert True\n", encoding="utf-8")
    monkeypatch.setenv(guard.RETIREMENT_ENV, approved)
    with pytest.raises(guard.VersionHistoryError, match="invalid test retirement approval configuration"):
        guard.preserve_tests(base, commit())


def test_an_approval_never_excuses_a_type_change_or_unreadable_test_source(repo, monkeypatch):
    path, base, commit = repo
    monkeypatch.setenv(guard.RETIREMENT_ENV, guard.retirement_digest("TestGroup::test_b, test_a"))
    path.write_text("def broken(", encoding="utf-8")
    with pytest.raises(guard.InvalidTestSource):
        guard.preserve_tests(base, commit())


def test_the_hosted_check_reads_the_owner_variable_not_pr_text():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/pr-identity.yml").read_text(encoding="utf-8")
    assert "SC_TEST_RETIREMENT_DIGESTS: ${{ vars.SC_TEST_RETIREMENT_DIGESTS }}" in text
    assert "pull_request.body" not in text and "labels.*.name, 'sc-test" not in text
