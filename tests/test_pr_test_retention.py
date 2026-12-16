"""Exercise the cheap trusted retention guard with real immutable Git objects."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import check_pr_identity as guard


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
