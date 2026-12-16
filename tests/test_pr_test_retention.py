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
