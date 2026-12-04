"""Impact-based test selection (#2314): import graph, blob-SHA cache, fail-closed."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import impact_select as imp  # noqa: E402


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


BASE = {
    "src/leaf.py": "X = 1\n",
    "src/mid.py": "import leaf\n",
    "src/top.py": "from mid import thing\n",
    "src/lonely.py": "Y = 2\n",
    "tests/conftest.py": "",
    "tests/test_top.py": "import top\n",
    "tests/test_lonely.py": "import lonely\n",
    "tests/test_named.py": "def test(): assert 'src/leaf.py'\n",
    "tests/test_dyn.py": "import importlib\nimportlib.import_module('lonely')\n",
}


def test_transitive_importers_are_selected(tmp_path):
    repo = _repo(tmp_path, BASE)
    sel = imp.select(["src/leaf.py"], repo)
    assert sel.full is False
    assert sorted(sel.tests) == ["tests/test_named.py", "tests/test_top.py"]


def test_unrelated_change_selects_only_its_tests(tmp_path):
    repo = _repo(tmp_path, BASE)
    sel = imp.select(["src/lonely.py"], repo)
    assert sorted(sel.tests) == ["tests/test_dyn.py", "tests/test_lonely.py"]


def test_changed_test_file_selects_itself(tmp_path):
    repo = _repo(tmp_path, BASE)
    assert imp.select(["tests/test_top.py"], repo).tests == ["tests/test_top.py"]


def test_conftest_and_config_fail_closed_to_full(tmp_path):
    repo = _repo(tmp_path, BASE)
    for changed in ("tests/conftest.py", "pyproject.toml"):
        sel = imp.select([changed], repo)
        assert sel.full and "fail-closed" in sel.reason
        assert len(sel.tests) == 4


def test_docs_only_selects_nothing_and_says_why(tmp_path):
    repo = _repo(tmp_path, {**BASE, "docs/a.md": "x"})
    sel = imp.select(["docs/a.md"], repo)
    assert sel.tests == [] and not sel.full


def test_data_file_selects_tests_that_name_it(tmp_path):
    repo = _repo(tmp_path, {**BASE, "tests/test_data.py": "open('tests/x-baseline.json')\n"})
    assert imp.select(["tests/x-baseline.json"], repo).tests == ["tests/test_data.py"]


def test_syntax_error_in_unchanged_file_fails_closed(tmp_path):
    repo = _repo(tmp_path, {**BASE, "src/mid.py": "def (:\n"})
    sel = imp.select(["src/leaf.py"], repo)
    assert sel.full


def test_blob_cache_reuses_parse_by_blob_sha(tmp_path):
    repo = _repo(tmp_path, BASE)
    cache = tmp_path / "cache.json"
    first = imp.build_index(repo, cache_path=cache)
    assert first.parsed == len(BASE)
    again = imp.build_index(repo, cache_path=cache)
    assert again.parsed == 0
    (repo / "src/lonely.py").write_text("Y = 3\n")
    third = imp.build_index(repo, cache_path=cache)
    assert third.parsed == 1


def test_blob_sha_matches_git(tmp_path):
    p = tmp_path / "f"
    p.write_bytes(b"hello\n")
    assert imp.blob_sha(p) == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_dependency_closure_lists_forward_files(tmp_path):
    repo = _repo(tmp_path, BASE)
    idx = imp.build_index(repo)
    assert idx.dependencies("tests/test_top.py") == {"src/top.py", "src/mid.py", "src/leaf.py"}


def test_max_depth_defers_far_tests_instead_of_dropping_them(tmp_path):
    repo = _repo(tmp_path, BASE)
    sel = imp.select(["src/leaf.py"], repo, max_depth=2)
    assert "tests/test_top.py" in sel.deferred and "tests/test_top.py" not in sel.tests
    assert "tests/test_named.py" in sel.tests  # names the file directly: distance 1
    full = imp.select(["src/leaf.py"], repo)
    assert sorted(sel.tests + sel.deferred) == sorted(full.tests)


def test_generic_identifier_strings_do_not_create_edges(tmp_path):
    files = {**BASE, "tests/test_words.py": "import json\nd = {}\nd.get('leaf')\n"}
    assert "tests/test_words.py" not in imp.select(["src/leaf.py"], _repo(tmp_path, files)).tests


STAMP = """diff --git a/src/version.py b/src/version.py
index 1..2 100644
--- a/src/version.py
+++ b/src/version.py
@@ -20,2 +20,2 @@ MINOR = 5
-PATCH = 800
-BUILD_ALLOCATION = "4b046394d2184189bfe92a6b5ac231abac94927f"
+PATCH = 801
+BUILD_ALLOCATION = "64ab36e9cd2184189bfe92a6b5ac231abac94927"
"""


def test_exact_version_stamp_diff_is_recognised():
    assert imp.version_stamp_only(STAMP)


def test_anything_else_in_the_diff_fails_closed():
    assert not imp.version_stamp_only("")
    assert not imp.version_stamp_only(STAMP.replace("PATCH = 801", "MINOR = 6"))
    assert not imp.version_stamp_only(STAMP.replace("+PATCH = 801", "+PATCH = 801  # x"))
    assert not imp.version_stamp_only(STAMP + "diff --git a/src/other.py b/src/other.py\n+X = 1\n")
    assert not imp.version_stamp_only(STAMP.replace("index 1..2 100644\n", "deleted file mode 100644\n"))
    assert not imp.version_stamp_only(STAMP.replace("src/version.py", "src/versionx.py"))


def test_stamp_commit_selects_only_version_tests_not_the_fanout(tmp_path):
    files = {**BASE, "src/version.py": "PATCH = 1\n", "tests/test_version_integrity.py": "import version\n",
             "scripts/ci/check_version_history.py": "import version\n",
             "tests/test_hist.py": "import check_version_history\n"}
    for k in ("tests/test_top.py", "tests/test_lonely.py"):
        files[k] = files[k] + "import version\n"
    repo = _repo(tmp_path, files)
    full = imp.select(["src/version.py"], repo)
    assert "tests/test_top.py" in full.tests  # ordinary version change: full fan-out
    sel = imp.select(["src/version.py"], repo, stamp_only=True)
    assert sorted(sel.tests) == ["tests/test_hist.py", "tests/test_version_integrity.py"]
    assert "version stamp" in sel.reason


def test_stamp_flag_never_narrows_a_multi_file_change(tmp_path):
    repo = _repo(tmp_path, {**BASE, "src/version.py": "PATCH = 1\n"})
    sel = imp.select(["src/version.py", "src/leaf.py"], repo, stamp_only=True)
    assert "tests/test_top.py" in sel.tests


def test_select_reuses_a_prebuilt_index_instead_of_reparsing(tmp_path, monkeypatch):
    repo = _repo(tmp_path, BASE)
    idx = imp.build_index(repo)
    monkeypatch.setattr(imp, "build_index", lambda *a, **k: (_ for _ in ()).throw(AssertionError("reparsed")))
    assert imp.select(["src/lonely.py"], repo, idx=idx).tests


def test_reverse_graph_built_once_per_index(tmp_path):
    idx = imp.build_index(_repo(tmp_path, BASE))
    # Selection must not iterate the forward adjacency after construction.
    class NoIteration(dict):
        def items(self):
            raise AssertionError("reverse graph rebuilt")
    idx._deps = NoIteration(idx._deps)
    for _ in range(100):
        assert imp.select(["src/leaf.py"], idx.root, idx=idx).tests == [
            "tests/test_named.py", "tests/test_top.py"]


def test_deleted_python_path_fails_closed_and_nested_tests_are_included(tmp_path):
    repo = _repo(tmp_path, {**BASE, "tests/nested/test_leaf.py": "import leaf\n"})
    idx = imp.build_index(repo)
    assert "tests/nested/test_leaf.py" in imp.select(["src/leaf.py"], repo, idx=idx).tests
    result = imp.select(["src/deleted.py"], repo, idx=idx)
    assert result.full
    assert result.tests == idx.tests
