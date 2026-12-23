"""Impact-based test selection (#2314): import graph, blob-SHA cache, fail-closed."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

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


def test_nonliteral_dynamic_import_tracks_possible_production_targets(tmp_path):
    files = {
        **BASE,
        "src/loader.py": "import importlib\ndef load(name): return importlib.import_module(name)\n",
        "src/late.py": "VALUE = 1\n",
        "tests/test_loader.py": "import loader\ndef test_load(): pass\n",
    }
    sel = imp.select(["src/late.py"], _repo(tmp_path, files))
    assert "tests/test_loader.py" in sel.tests
    assert "tests/test_lonely.py" not in sel.tests
    assert "tests/test_top.py" not in sel.tests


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


# --- config-only pyproject.toml edits (#3444 follow-up) --------------------------------

PYPROJECT = """[project]
name = "x"
dependencies = ["a"]

[tool.setuptools]
py-modules = ["leaf", "mid"]

[tool.pytest.ini_options]
addopts = "-q"

[tool.ruff]
line-length = 100

[tool.mypy]
files = ["src/leaf.py"]

[tool.coverage.report]
fail_under = 38

[tool.coverage.run]
branch = true
"""

needs_tomllib = __import__("pytest").mark.skipif(sys.version_info < (3, 11), reason="tomllib is 3.11+")


def _edit(old: str, new: str) -> str:
    assert old in PYPROJECT
    return PYPROJECT.replace(old, new)


@needs_tomllib
def test_tool_config_only_edits_narrow_to_pyproject_readers():
    for edited in (_edit('files = ["src/leaf.py"]', 'files = ["src/leaf.py", "src/mid.py"]'),
                   _edit("line-length = 100", "line-length = 120"),
                   _edit("fail_under = 38", "fail_under = 40")):
        assert imp.pyproject_narrowing(PYPROJECT, edited) == [imp.PYPROJECT_CONFIG]


@needs_tomllib
def test_py_modules_addition_only_adds_the_module_to_the_import_graph_selection():
    new = _edit('["leaf", "mid"]', '["leaf", "mid", "top"]')
    assert imp.pyproject_narrowing(PYPROJECT, new) == [imp.PYPROJECT_CONFIG, "src/top.py"]
    reordered_and_added = _edit('["leaf", "mid"]', '["top", "mid", "leaf"]')
    assert imp.pyproject_narrowing(PYPROJECT, reordered_and_added) == [imp.PYPROJECT_CONFIG, "src/top.py"]


@needs_tomllib
def test_removal_duplicate_mixed_or_any_other_section_stays_fail_closed():
    closed = [
        _edit('["leaf", "mid"]', '["leaf"]'),                                  # removal
        _edit('["leaf", "mid"]', '["leaf", "top"]'),                           # swap = removal + add
        _edit('["leaf", "mid"]', '["leaf", "mid", "mid"]'),                    # duplicate
        _edit('["leaf", "mid"]', '["leaf", "mid", "top"]').replace('"a"', '"b"'),  # add + deps
        _edit('["leaf", "mid"]', '["leaf", "mid", "top"]\nzip-safe = false'),  # other setuptools key
        _edit('dependencies = ["a"]', 'dependencies = ["a", "b"]'),            # [project]
        _edit('addopts = "-q"', 'addopts = "-q -x"'),                          # pytest config
        _edit("branch = true", "branch = false"),                              # coverage.run
        PYPROJECT + "\n[build-system]\nrequires = []\n",                      # new section
        PYPROJECT + "\n[tool.unknown]\nx = 1\n",                              # unknown section
        _edit("line-length = 100", "line-length = 120").replace('"a"', '"b"'),  # config + deps
        "not = [toml",                                                        # unparsable
    ]
    for new in closed:
        assert imp.pyproject_narrowing(PYPROJECT, new) is None, new
    assert imp.pyproject_narrowing("not = [toml", PYPROJECT) is None


def test_without_tomllib_pyproject_stays_fail_closed(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_tomllib(name, *args, **kwargs):
        if name == "tomllib":
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_tomllib)
    assert imp.pyproject_narrowing(PYPROJECT, PYPROJECT) is None


@needs_tomllib
def test_narrowed_selection_runs_pyproject_readers_packaging_and_added_module_tests(tmp_path):
    root = _repo(tmp_path, {**BASE, "tests/test_reads_config.py": "def test(): assert 'pyproject.toml'\n",
                            "tests/test_wheel_packaging.py": "def test(): pass\n"})
    new = _edit('["leaf", "mid"]', '["leaf", "mid", "top"]')
    changed = imp.narrow_pyproject(["pyproject.toml", "src/top.py"], PYPROJECT, new)
    assert changed == ["src/top.py", imp.PYPROJECT_CONFIG]
    sel = imp.select(changed, root)
    assert not sel.full
    assert set(sel.tests) == {"tests/test_reads_config.py", "tests/test_wheel_packaging.py", "tests/test_top.py"}
    # unproven edits keep the plain name, which stays a full-suite trigger
    unchanged = imp.narrow_pyproject(["pyproject.toml"], PYPROJECT, _edit('"a"', '"b"'))
    assert unchanged == ["pyproject.toml"] and imp.select(unchanged, root).full
    assert imp.narrow_pyproject(["pyproject.toml"], None, PYPROJECT) == ["pyproject.toml"]


def test_importers_of_runtime_pyproject_readers_are_selected(tmp_path):
    root = _repo(tmp_path, {**BASE, "src/lonely.py": "PATH = 'pyproject.toml'\nY = 2\n"})
    sel = imp.select([imp.PYPROJECT_CONFIG], root)
    assert not sel.full and "tests/test_lonely.py" in sel.tests  # imports a module that reads it
    assert "tests/test_dyn.py" in sel.tests                      # dynamic importer too
    assert "tests/test_top.py" not in sel.tests                   # nothing on its path reads it


def test_marker_keeps_a_trigger_basename_so_older_readers_fail_closed():
    assert Path(imp.PYPROJECT_CONFIG).name == "pyproject.toml"
    assert Path(imp.PYPROJECT_CONFIG).name in imp.FULL_TRIGGERS


@pytest.mark.parametrize("marker", ["pyproject.toml#config", "pyproject.toml#anything", "src/x.py#y",
                                    "other/pyproject.toml", "conftest.py.orig", "config-only/conftest.py"])
def test_unknown_or_retired_markers_select_the_full_suite(tmp_path, marker):
    sel = imp.select([marker], _repo(tmp_path, BASE))
    assert sel.full and sel.tests == imp.build_index(tmp_path).tests


def test_implicit_fixture_helper_change_selects_all_tests(tmp_path):
    repo = _repo(tmp_path, {**BASE, "conftest.py": "import helper\n",
                            "tests/helper.py": "import leaf\n"})
    idx = imp.build_index(repo)
    assert {"conftest.py", "tests/helper.py", "src/leaf.py"} <= idx.shared
    sel = imp.select(["src/leaf.py"], repo, idx=idx)
    assert sel.full and sel.tests == idx.tests


def test_fake_receiver_import_is_indexed(tmp_path):
    repo = _repo(tmp_path, {**BASE, "fakecast/receiver.py": "class Receiver: pass\n",
                            "tests/test_fake.py": "from fakecast.receiver import Receiver\n"})
    sel = imp.select(["fakecast/receiver.py"], repo)
    assert not sel.full and sel.tests == ["tests/test_fake.py"]


# --- what conftest really runs for every test (#8840) ---------------------------------------

LAZY = {
    "src/leaf.py": "X = 1\n",
    "src/heavy.py": "def deep():\n    import leaf\ndef probe(): pass\n",
    "src/other.py": "Z = 1\n",
    "tests/test_heavy.py": "import heavy\n",
    "tests/test_other.py": "import other\n",
}
AUTOUSE = ("import pytest\n\n@pytest.fixture(autouse=True)\ndef _stub(monkeypatch):\n"
           "    import heavy\n    monkeypatch.setattr(heavy, 'probe', None)\n")


def test_autouse_patch_import_keeps_only_the_module_itself_shared(tmp_path):
    repo = _repo(tmp_path, {**LAZY, "tests/conftest.py": AUTOUSE})
    sel = imp.select(["src/leaf.py"], repo)
    assert not sel.full and sel.tests == ["tests/test_heavy.py"]
    assert imp.select(["src/heavy.py"], repo).full
    assert "src/leaf.py" in imp.build_index(repo).shared  # the pass cache still keys on it


@pytest.mark.parametrize("conftest", [
    "import heavy\n",
    "def _roots():\n    import heavy\nROOTS = _roots()\n",           # helper run at module level
    "def pytest_configure(config):\n    import heavy\n",
    "import pytest\n@pytest.fixture(name='x')\ndef _f():\n    import heavy\n",  # unrecognised form
    "import pytest\n@pytest.fixture(autouse=True)\ndef _f():\n    import heavy\n    heavy.probe()\n",
    "pytest_plugins = ['heavy']\n",
])
def test_code_conftest_runs_keeps_its_whole_closure_shared(tmp_path, conftest):
    repo = _repo(tmp_path, {**LAZY, "tests/conftest.py": conftest})
    assert imp.select(["src/leaf.py"], repo).full


def test_opt_in_fixture_imports_follow_the_tests_that_ask(tmp_path):
    repo = _repo(tmp_path, {
        **LAZY,
        "tests/conftest.py": "import pytest\n@pytest.fixture\ndef runtime():\n    import heavy\n",
        "tests/test_asks.py": "def test_a(runtime): pass\n",
        "tests/test_marks.py": "import pytest\npytestmark = pytest.mark.usefixtures('runtime')\n",
        "tests/test_computed.py": "def test_c(request): request.getfixturevalue('run' + 'time')\n",
    })
    sel = imp.select(["src/leaf.py"], repo)
    assert not sel.full
    assert sel.tests == ["tests/test_asks.py", "tests/test_computed.py", "tests/test_heavy.py",
                         "tests/test_marks.py"]


@pytest.mark.parametrize("effect", ["import atexit\natexit.register(print)\n",
                                    "import os\nos.environ['A'] = '1'\n"])
def test_lazy_import_that_changes_other_state_stays_shared(tmp_path, effect):
    repo = _repo(tmp_path, {**LAZY, "src/leaf.py": effect, "tests/conftest.py": AUTOUSE})
    assert imp.select(["src/leaf.py"], repo).full


def test_fixture_only_import_reached_by_no_test_fails_closed(tmp_path):
    files = {k: v for k, v in LAZY.items() if k != "tests/test_heavy.py"}
    walk = "from pathlib import Path\nFILES = list(Path(__file__).parent.rglob('*.py'))\n"
    repo = _repo(tmp_path, {**files, "tests/conftest.py": AUTOUSE, "tests/test_walk.py": walk})
    assert imp.select(["src/leaf.py"], repo).full


def test_conftest_data_file_fails_closed(tmp_path):
    repo = _repo(tmp_path, {**BASE, "tests/conftest.py": "P = 'quarantine.json'\n"})
    assert imp.select(["tests/quarantine.json"], repo).full


def test_stdlib_submodule_import_is_not_a_repo_module(tmp_path):
    repo = _repo(tmp_path, {**BASE, "src/server.py": "", "tests/test_http.py": "import http.server\n"})
    assert imp.select(["src/server.py"], repo).tests == []


@pytest.mark.parametrize("extra, bounded", [("", True), ("_LAZY['x'] = 'other'\n", False)])
def test_lazy_reexport_table_is_bounded_only_while_constant(tmp_path, extra, bounded):
    loader = ("import importlib\n_LAZY = {'leaf': ('X',)}\n" + extra +
              "def __getattr__(name):\n    for module, names in _LAZY.items():\n"
              "        if name in names:\n            return getattr(importlib.import_module(module), name)\n")
    repo = _repo(tmp_path, {**LAZY, "src/loader.py": loader, "tests/test_loader.py": "import loader\n"})
    assert ("tests/test_loader.py" in imp.select(["src/other.py"], repo).tests) is not bounded
    assert "tests/test_loader.py" in imp.select(["src/leaf.py"], repo).tests


def test_tree_walking_tests_are_owed_for_any_python_change(tmp_path):
    walk = "from pathlib import Path\nFILES = list(Path(__file__).parent.rglob('*.py'))\n"
    repo = _repo(tmp_path, {**BASE, "docs/a.md": "x", "tests/test_ratchet.py": walk})
    sel = imp.select(["src/lonely.py"], repo, max_depth=1)
    assert "tests/test_ratchet.py" in sel.deferred
    assert "tests/test_ratchet.py" in imp.select(["src/lonely.py"], repo).tests
    assert imp.select(["docs/a.md"], repo).tests == []


def test_fixture_built_on_a_fixture_is_not_narrowed(tmp_path):
    conftest = ("import pytest\n@pytest.fixture\ndef inner():\n    import heavy\n"
                "@pytest.fixture\ndef outer(inner): pass\n")
    repo = _repo(tmp_path, {**LAZY, "tests/conftest.py": conftest})
    assert imp.select(["src/leaf.py"], repo).full


def test_pass_cache_does_not_reuse_a_tree_walking_test_after_an_unimported_edit(tmp_path):
    import result_cache as rc
    walk = "from pathlib import Path\nFILES = list(Path(__file__).parent.rglob('*.py'))\n"
    repo = _repo(tmp_path, {**BASE, "tests/test_ratchet.py": walk})
    before = imp.build_index(repo)
    keys = {t: rc.key_for(t, before) for t in ("tests/test_ratchet.py", "tests/test_top.py")}
    (repo / "src/lonely.py").write_text("Y = 3\n")
    after = imp.build_index(repo)
    assert rc.key_for("tests/test_ratchet.py", after) != keys["tests/test_ratchet.py"]
    assert rc.key_for("tests/test_top.py", after) == keys["tests/test_top.py"]


def test_import_time_decorator_registration_stays_shared(tmp_path):
    effect = "import atexit\n@atexit.register\ndef bye(): pass\n"
    repo = _repo(tmp_path, {**LAZY, "src/leaf.py": effect, "tests/conftest.py": AUTOUSE})
    assert imp.select(["src/leaf.py"], repo).full


@pytest.mark.parametrize("declaration", [
    'pytest_plugins = ["permit"]',
    'pytest_plugins = ("permit",)',
    'pytest_plugins = "ci.permit"',
    'pytest_plugins: list[str] = ["permit"]',
])
def test_root_declared_pytest_plugin_and_transitive_helpers_are_shared(tmp_path, declaration):
    repo = _repo(tmp_path, {**BASE, "conftest.py": declaration + "\n",
                            "scripts/ci/permit.py": "import permit_helper\n",
                            "scripts/ci/permit_helper.py": "VALUE = 1\n"})
    idx = imp.build_index(repo)
    assert {"conftest.py", "scripts/ci/permit.py", "scripts/ci/permit_helper.py"} <= idx.shared
    for path in ("scripts/ci/permit.py", "scripts/ci/permit_helper.py"):
        result = imp.select([path], repo, idx=idx)
        assert result.full and result.tests == idx.tests
    assert not imp.select(["src/lonely.py"], repo, idx=idx).full


@pytest.mark.parametrize("declaration", [
    "pytest_plugins = get_plugins()",
    "pytest_plugins = [plugin_name]",
    "pytest_plugins += extra_plugins",
])
def test_uncertain_root_plugin_declaration_fails_closed(tmp_path, declaration):
    repo = _repo(tmp_path, {**BASE, "conftest.py": declaration + "\n"})
    idx = imp.build_index(repo)
    assert idx.shared == set(idx.records)
    for path in ("src/lonely.py", "tests/test_lonely.py"):
        result = imp.select([path], repo, idx=idx)
        assert result.full and result.tests == idx.tests


def test_declared_plugin_is_a_dependency_even_without_an_import(tmp_path):
    repo = _repo(tmp_path, {**BASE, "tests/test_plugin.py": 'pytest_plugins = ["fixture_helpers"]\n',
                            "tests/fixture_helpers.py": "VALUE = 1\n"})
    result = imp.select(["tests/fixture_helpers.py"], repo)
    assert not result.full and result.tests == ["tests/test_plugin.py"]


@pytest.mark.parametrize("path", ["tests/quarantine.json", ".pytest.ini"])
def test_shared_non_python_policy_change_including_deletion_selects_all(tmp_path, path):
    # The changed file need not still exist in the tree.
    repo = _repo(tmp_path, BASE)
    idx = imp.build_index(repo)
    result = imp.select([path], repo, idx=idx)
    assert result.full and result.tests == idx.tests


def test_old_cached_ast_records_cannot_hide_declared_plugins(tmp_path):
    import json

    repo = _repo(tmp_path, {**BASE, "conftest.py": 'pytest_plugins = ["permit"]\n',
                            "scripts/ci/permit.py": "VALUE = 1\n"})
    cache = repo / "index.json"
    cache.write_text(json.dumps({"version": 2, "blobs": {
        imp.blob_sha(repo / "conftest.py"): {"names": [], "strings": []}}}), encoding="utf-8")
    idx = imp.build_index(repo, cache)
    assert "scripts/ci/permit.py" in idx.shared
    assert idx.parsed == len(idx.records)
