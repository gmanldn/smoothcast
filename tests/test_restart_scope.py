"""Restart-scope classifier: a pure diff verdict that fails safe to core (#1971)."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import install_location
import managed_generations as mg
import restart_scope as rs

DIG_A = "a" * 64
DIG_B = "b" * 64
VERSION_PATH = "src/version.py"


def entry(digest: str = DIG_A, size: int = 1) -> dict:
    return {"size": size, "sha256": digest}


def manifest(**paths: str) -> dict:
    return {name: entry(digest=digest) for name, digest in paths.items()}


class Readers:
    """Byte readers that record every call, to prove what the classifier reads."""

    def __init__(self, old: bytes | None = None, new: bytes | None = None):
        self.old, self.new = old, new
        self.calls: list[str] = []

    def read_old(self, path: str) -> bytes | None:
        self.calls.append(path)
        assert path == VERSION_PATH, f"unexpected read: {path}"
        return self.old

    def read_new(self, path: str) -> bytes | None:
        self.calls.append(path)
        assert path == VERSION_PATH, f"unexpected read: {path}"
        return self.new


def classify(old: dict, new: dict, old_bytes: bytes | None = None,
             new_bytes: bytes | None = None) -> rs.Verdict:
    readers = Readers(old_bytes, new_bytes)
    verdict = rs.classify(old, new, read_old=readers.read_old, read_new=readers.read_new)
    assert isinstance(verdict, rs.Verdict)
    assert verdict.scope in (rs.SCOPE_NONE, rs.SCOPE_CORE)
    return verdict


# --- version.py fixtures (mimic the real file's identity constants) ----------

VERSION_OLD = '''"""SmoothCast's single authoritative semantic version."""
from __future__ import annotations

import ast
import re

MAJOR = 2
MINOR = 4
PATCH = 39
BUILD_ALLOCATION = "1c56bf789c853f51dd7bd97589625d9ef8edbf03"

__version__ = f"{MAJOR}.{MINOR}.{PATCH}"


def label() -> str:
    """Canonical human-readable version."""
    return f"v{__version__}"
'''

VERSION_IDENTITY_NEW = VERSION_OLD.replace("PATCH = 39", "PATCH = 40").replace(
    '"1c56bf789c853f51dd7bd97589625d9ef8edbf03"', '"' + "c" * 40 + '"')


def version_entry(raw: bytes) -> dict:
    return entry(hashlib.sha256(raw).hexdigest(), len(raw))


def test_identical_manifests_need_no_restart():
    files = manifest(**{"src/app.py": DIG_A, "README.md": DIG_A})
    verdict = classify(files, dict(files))
    assert verdict.scope == rs.SCOPE_NONE
    assert verdict.reason == "identical"
    assert verdict.total_changed == 0


def test_docs_and_tests_and_root_readme_are_non_loaded():
    old = manifest(**{"docs/x.md": DIG_A, "tests/keep.py": DIG_A, "README.md": DIG_A})
    new = manifest(**{"docs/x.md": DIG_B, "tests/keep.py": DIG_B, "README.md": DIG_B})
    verdict = classify(old, new)
    assert verdict.scope == rs.SCOPE_NONE
    assert verdict.reason == "non_loaded_only"

    added = classify(old, {**old, "tests/test_x.py": entry(DIG_B)})
    assert added.scope == rs.SCOPE_NONE

    before, after = VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode()
    combo = classify(
        {**manifest(**{"docs/a.md": DIG_A, "tests/t.py": DIG_A}), VERSION_PATH: version_entry(before)},
        {**manifest(**{"docs/a.md": DIG_B, "tests/t.py": DIG_B}), VERSION_PATH: version_entry(after)},
        before, after)
    assert combo.scope == rs.SCOPE_NONE
    assert combo.reason == "non_loaded_only"


def test_identity_only_version_bump_is_non_loaded():
    before, after = VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode()
    old = {VERSION_PATH: version_entry(before)}
    new = {VERSION_PATH: version_entry(after)}
    verdict = classify(old, new, before, after)
    assert verdict.scope == rs.SCOPE_NONE
    assert verdict.reason == "non_loaded_only"


@pytest.mark.parametrize("path", [
    "src/app.py", "setup/install.py", "data/cast-control.png", "sc.py", "bounce.py",
    "scripts/x.py", "scripts/cid.py", "setup/packaging/x.py", "packaging", "fakecast/x.py",
    "data/parity.yaml", "data/other.yml", "data/sub/parity.yml", "src/.dockerignore", "smoothcast", "SmoothCast.bat",
    "pyproject.toml", "setup.py",
])
def test_loaded_paths_force_core(path):
    verdict = classify(manifest(**{path: DIG_A}), manifest(**{path: DIG_B}))
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "loaded_path_changed"
    assert verdict.core_paths == (path,)


# Owner ruling 28 Dec 2026 (#1973 item 4): updates to these alone need no restart.
UNUSED_BY_THE_APP = ("scripts/ci/x.py", "packaging/flatpak/x.json", ".dockerignore",
                     "data/parity.yml", "data/mesh_basics.yml")


@pytest.mark.parametrize("path", UNUSED_BY_THE_APP)
def test_build_only_paths_need_no_restart_but_never_excuse_a_loaded_one(path):
    for old, new in (({path: DIG_A}, {path: DIG_B}), ({"LICENSE": DIG_A}, {"LICENSE": DIG_A, path: DIG_A})):
        verdict = classify(manifest(**old), manifest(**new))
        assert (verdict.scope, verdict.reason) == (rs.SCOPE_NONE, "non_loaded_only")
    mixed = classify(manifest(**{path: DIG_A, "src/app.py": DIG_A}), manifest(**{path: DIG_B, "src/app.py": DIG_B}))
    assert mixed.scope == rs.SCOPE_CORE and mixed.core_paths == ("src/app.py",)


ROOT = Path(__file__).resolve().parents[1]
_BUILD_ONLY = re.compile(r"scripts[\\/.]+ci\b|(?:^|[\s\\/\"'])packaging[\\/]|^packaging$|^ci$|\.dockerignore"
                         r"|parity\.ya?ml|mesh_basics|\*\.ya?ml")


def _build_only_uses(name: str, source: str) -> list[str]:
    """Code (not comments or docstrings) that names a path an update may change without a restart."""
    if not name.endswith(".py"):
        lines = (line for line in source.splitlines() if not re.match(r"\s*(?:#|::|rem\b|//)", line, re.I))
        return [line.strip() for line in lines if _BUILD_ONLY.search(line)]
    tree = ast.parse(source)
    prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    named = [node.value for node in ast.walk(tree)
             if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            named += [alias.name for alias in node.names if alias.name.startswith("scripts.")]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "scripts":
            named += [f"{node.module}.{alias.name}" for alias in node.names]
    return [text for text in named if _BUILD_ONLY.search(text)]


@pytest.mark.parametrize("source", [
    'open(ROOT / "data" / "parity.yml")', 'open("data/mesh_basics.yml")', 'ROOT / "packaging" / "x"',
    'run(["python3", "scripts/ci/x.py"])', 'ROOT / "scripts" / "ci"', "from scripts.ci import x",
    "from scripts import ci", "import scripts.ci.x", 'f"{ROOT}/packaging/x"', '(ROOT / "data").glob("*.yml")',
    'read(".dockerignore")',
])
def test_the_use_detector_catches_each_way_of_reaching_a_build_only_path(source):
    assert _build_only_uses("x.py", source)
    assert not _build_only_uses("x.py", f"'''Doc: {source}'''\n# {source}\n")
    assert _build_only_uses("x.sh", "cp packaging/x .") and not _build_only_uses("x.sh", "# cp packaging/x .")


def test_the_app_never_uses_a_path_that_updates_without_a_restart():
    """If this fails, the app now loads the file: take it off the list in setup/restart_scope.py."""
    files = [ROOT / "sc.py", *(ROOT / "src").rglob("*"), *(ROOT / "setup").rglob("*")]
    code = [path for path in files if path.suffix in {".py", ".sh", ".bat", ".ps1"}
            and path != ROOT / "setup" / "restart_scope.py"]
    assert len(code) > 100
    found = {str(path.relative_to(ROOT)): uses for path in code
             if (uses := _build_only_uses(path.name, path.read_text(encoding="utf-8", errors="replace")))}
    assert not found


def test_removed_source_is_core():
    old = manifest(**{"src/x.py": DIG_A, "README.md": DIG_A})
    new = manifest(**{"README.md": DIG_A})
    verdict = classify(old, new)
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.core_paths == ("src/x.py",)


def test_removed_and_added_version_is_core():
    removed = classify(manifest(**{VERSION_PATH: DIG_A, "README.md": DIG_A}),
                       manifest(**{"README.md": DIG_A}))
    assert removed.scope == rs.SCOPE_CORE
    added = classify(manifest(**{"README.md": DIG_A}),
                     manifest(**{VERSION_PATH: DIG_A, "README.md": DIG_A}))
    assert added.scope == rs.SCOPE_CORE


@pytest.mark.parametrize("mutated", [
    VERSION_OLD.replace("\n\ndef label", "\n\ndef extra():\n    return 1\n\n\ndef label"),
    VERSION_OLD.replace("import re", "import re\nimport sys"),
    VERSION_OLD.replace('__version__ = f"{MAJOR}.{MINOR}.{PATCH}"',
                        '__version__ = f"{MAJOR}.{MINOR}.{PATCH}-x"'),
    VERSION_OLD.replace('"""SmoothCast\'s single authoritative semantic version."""',
                        '"""A different module docstring."""'),
])
def test_non_identity_version_edits_are_core(mutated):
    assert mutated != VERSION_OLD
    before, after = VERSION_OLD.encode(), mutated.encode()
    verdict = classify({VERSION_PATH: version_entry(before)}, {VERSION_PATH: version_entry(after)},
                       before, after)
    assert verdict.scope == rs.SCOPE_CORE


def test_syntax_error_non_utf8_oversized_and_missing_version_are_core():
    core = manifest(**{VERSION_PATH: DIG_A})
    other = manifest(**{VERSION_PATH: DIG_B})
    for bad in (b"PATCH = (", b"\xff\xfe\x00bad", b"#" * (rs.MAX_VERSION_BYTES + 1), None):
        verdict = classify(core, other, VERSION_OLD.encode(), bad)
        assert verdict.scope == rs.SCOPE_CORE, bad


def test_version_identity_only_function_directly():
    assert rs.version_identity_only(VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode())
    assert rs.version_identity_only(VERSION_OLD.encode(),
                                    VERSION_OLD.replace("PATCH = 39", "PATCH = 12345").encode())
    changed_expr = VERSION_OLD.replace('__version__ = f"{MAJOR}.{MINOR}.{PATCH}"',
                                       '__version__ = f"{MINOR}.{MAJOR}.{PATCH}"')
    assert not rs.version_identity_only(VERSION_OLD.encode(), changed_expr.encode())
    assert not rs.version_identity_only(VERSION_OLD.encode(), b"PATCH = (")
    assert not rs.version_identity_only(None, b"x")  # type: ignore[arg-type]


def test_bytecode_cache_differences_alone_are_ignored():
    old = manifest(**{"src/__pycache__/x.cpython-311.pyc": DIG_A})
    new = manifest(**{"src/__pycache__/x.cpython-311.pyc": DIG_B})
    verdict = classify(old, new)
    assert verdict.scope == rs.SCOPE_NONE
    assert verdict.reason == "identical"


def test_a_new_installation_against_the_whole_repository_is_a_proven_restart():
    """An installation holds only the parts it runs; the update holds every test as well (#10851)."""
    parts = {name for name, _path in install_location._source_items(ROOT)}
    names = [path.relative_to(ROOT) for path in ROOT.rglob("*")
             if path.is_file() and not install_location.IGNORED & set(path.relative_to(ROOT).parts)]
    new = {name.as_posix(): entry(DIG_A) for name in names}
    old = {name.as_posix(): entry(DIG_A) for name in names if name.parts[0] in parts}
    old["src/portal.py"] = entry(DIG_B)
    verdict = classify(old, new)
    assert (verdict.scope, verdict.reason) == (rs.SCOPE_CORE, "loaded_path_changed")
    assert "src/portal.py" in verdict.core_paths


def test_many_files_the_app_never_loads_need_no_restart():
    new = {"src/app.py": entry(DIG_A), **{f"tests/test_{i:04d}.py": entry(DIG_A) for i in range(rs.MAX_CHANGED_PATHS + 1)}}
    verdict = classify({"src/app.py": entry(DIG_A)}, new)
    assert (verdict.scope, verdict.reason) == (rs.SCOPE_NONE, "non_loaded_only")
    assert len(verdict.changed_paths) == rs.MAX_CHANGED_PATHS_REPORTED


def test_oversized_change_set_is_bounded_core():
    names = {f"src/mod{i:04d}.py": entry(DIG_A) for i in range(rs.MAX_CHANGED_PATHS + 1)}
    new = {name: entry(DIG_B) for name in names}
    verdict = classify(names, new)
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "oversized"
    assert verdict.total_changed == rs.MAX_CHANGED_PATHS + 1


@pytest.mark.parametrize("bad", [
    None, [], 123, "not-a-manifest", {},
    {"../escape.py": entry()},
    {"/absolute.py": entry()},
    {"A.py": entry(), "a.py": entry()},
    {"x.py": {"size": 1, "sha256": "Z" * 64}},
    {"x.py": {"size": -1, "sha256": DIG_A}},
    {"x.py": {"size": 1, "sha256": "short"}},
    {"x.py": {"size": 1}},
    {"x.py": "not-a-dict"},
])
def test_invalid_manifests_fail_safe_to_core(bad):
    verdict = rs.classify(bad, manifest(**{"README.md": DIG_A}),
                          read_old=lambda _p: None, read_new=lambda _p: None)
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "invalid_manifest"

    verdict = rs.classify(manifest(**{"README.md": DIG_A}), bad,
                          read_old=lambda _p: None, read_new=lambda _p: None)
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "invalid_manifest"


def test_too_many_manifest_entries_fail_safe_to_core():
    huge = {f"src/m{i}.py": entry() for i in range(mg.MAX_FILES + 1)}
    verdict = rs.classify(huge, manifest(**{"README.md": DIG_A}),
                          read_old=lambda _p: None, read_new=lambda _p: None)
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "invalid_manifest"


def test_truncation_sorted_and_deterministic():
    loaded = {f"src/mod{i:04d}.py": entry(DIG_A) for i in range(30)}
    new = {name: entry(DIG_B) for name in loaded}
    first = classify(loaded, new)
    second = classify(loaded, new)
    assert first == second
    assert first.scope == rs.SCOPE_CORE
    assert len(first.core_paths) == rs.MAX_CORE_PATHS
    assert list(first.core_paths) == sorted(first.core_paths)
    assert len(first.changed_paths) == 30
    assert list(first.changed_paths) == sorted(first.changed_paths)

    docs = {f"docs/f{i:04d}.md": entry(DIG_A) for i in range(60)}
    docs_new = {name: entry(DIG_B) for name in docs}
    verdict = classify(docs, docs_new)
    assert verdict.scope == rs.SCOPE_NONE
    assert verdict.reason == "non_loaded_only"
    assert verdict.total_changed == 60
    assert len(verdict.changed_paths) == rs.MAX_CHANGED_PATHS_REPORTED


def test_only_version_path_is_ever_read():
    readers = Readers(VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode())
    rs.classify(manifest(**{"src/app.py": DIG_A, "docs/x.md": DIG_A}),
                manifest(**{"src/app.py": DIG_B, "docs/x.md": DIG_B}),
                read_old=readers.read_old, read_new=readers.read_new)
    assert readers.calls == []
    readers = Readers(VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode())
    rs.classify(manifest(**{VERSION_PATH: DIG_A}), manifest(**{VERSION_PATH: DIG_B}),
                read_old=readers.read_old, read_new=readers.read_new)
    assert readers.calls == [VERSION_PATH, VERSION_PATH]


def test_module_imports_no_gi(monkeypatch):
    import builtins
    import importlib

    real_import = builtins.__import__

    def guard(name, *args, **kwargs):
        if name == "gi" or name.startswith("gi."):
            raise AssertionError("restart_scope must not import gi")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guard)
    importlib.reload(rs)


def test_diff_manifests_reports_added_removed_and_modified():
    old = manifest(**{"a.py": DIG_A, "b.py": DIG_A})
    new = manifest(**{"b.py": DIG_B, "c.py": DIG_A})
    changes = {c.path: c.kind for c in rs.diff_manifests(old, new)}
    assert changes == {"a.py": "removed", "b.py": "modified", "c.py": "added"}
    assert {c.path for c in rs.diff_manifests(old, new)} == set(changes)


def test_version_fixture_hashes_are_inline_and_parseable():
    for text in (VERSION_OLD, VERSION_IDENTITY_NEW):
        source = text.encode("utf-8")
        assert hashlib.sha256(source).hexdigest()
        assert rs.version_identity_only(source, source)


@pytest.mark.parametrize("value", ["compute_version()", "True", "-1", "1.0", "'40'", "39 + 1"])
def test_executable_or_noncanonical_version_identity_requires_core(value):
    changed = VERSION_OLD.replace("PATCH = 39", f"PATCH = {value}")
    assert not rs.version_identity_only(VERSION_OLD.encode(), changed.encode())


def test_duplicate_identity_and_invalid_allocation_require_core():
    duplicate = VERSION_OLD.replace("PATCH = 39", "PATCH = 39\nPATCH = 40")
    assert not rs.version_identity_only(duplicate.encode(), duplicate.encode())
    allocation = VERSION_OLD.replace('"1c56bf789c853f51dd7bd97589625d9ef8edbf03"', '"not-a-sha"')
    assert not rs.version_identity_only(VERSION_OLD.encode(), allocation.encode())


def test_encoding_cookie_that_changes_code_semantics_requires_core():
    old = ("# coding: utf-8\n" + VERSION_OLD + "\nmessage = 'café'\n").encode()
    new = old.replace(b"coding: utf-8", b"coding: latin-1")
    assert not rs.version_identity_only(old, new)


@pytest.mark.parametrize("error", [OSError, ValueError, TypeError, RecursionError])
@pytest.mark.parametrize("side", ["old", "new"])
def test_unreadable_version_is_not_positive_restart_proof(error, side):
    def broken(_path):
        raise error("unavailable")
    old = manifest(**{VERSION_PATH: DIG_A})
    new = manifest(**{VERSION_PATH: DIG_B})
    verdict = rs.classify(old, new,
                          read_old=broken if side == "old" else lambda _: VERSION_OLD.encode(),
                          read_new=broken if side == "new" else lambda _: VERSION_IDENTITY_NEW.encode())
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "unreadable_version"
    assert verdict.core_paths == (VERSION_PATH,)


def test_missing_version_bytes_do_not_supply_positive_restart_proof():
    verdict = classify(manifest(**{VERSION_PATH: DIG_A}),
                       manifest(**{VERSION_PATH: DIG_B}), VERSION_OLD.encode(), None)
    assert verdict.reason == "unreadable_version"


def test_ast_comparison_recursion_fails_closed(monkeypatch):
    def too_deep(*args, **kwargs):
        raise RecursionError("deep AST")
    monkeypatch.setattr(rs.ast, "dump", too_deep)
    assert not rs.version_identity_only(VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode())


# #8232: advisory plans must retain the complete old AND new dependency closure.
def _service_views(*, shared=False, removed=False, extra=None):
    import service_restart_scope as ss

    roots = {name: ("src/" + name + ".py",) for name in ss.SERVICES}
    edges = {path[0]: () for path in roots.values()}
    edges["src/portal.py"] = ("src/web_helper.py",)
    edges["src/web_helper.py"] = ("src/deep.py",)
    edges["src/deep.py"] = ()
    if shared:
        edges["src/cast-agent.py"] = ("src/deep.py",)
    if removed:
        edges["src/portal.py"] = ()
        del edges["src/web_helper.py"]
        del edges["src/deep.py"]
    files = {name: entry() for name in edges}
    if extra:
        files.update(extra)
    return files, ss.DependencyView(ss.manifest_digest(rs._validated(files)), roots, edges)


def _service_plan(old, new, old_view, new_view, old_bytes=None, new_bytes=None):
    import service_restart_scope as ss

    return ss.plan(old, new, old_view=old_view, new_view=new_view,
                   read_old=lambda _: old_bytes, read_new=lambda _: new_bytes)


def _bind_service_view(view, files):
    from dataclasses import replace
    import service_restart_scope as ss

    return replace(view, manifest_digest=ss.manifest_digest(rs._validated(files)))


@pytest.mark.parametrize("shared,expected", [(False, ("portal",)),
                                            (True, ("portal", "cast-agent"))])
def test_transitive_shared_dependencies_expand_restart_scope(shared, expected):
    old, view = _service_views(shared=shared)
    new = {**old, "src/deep.py": entry(DIG_B)}
    verdict = _service_plan(old, new, view, _bind_service_view(view, new))
    assert verdict.selective and verdict.affected == expected


def test_removed_dependencies_are_still_owned_by_the_old_generation():
    old, before = _service_views()
    new, after = _service_views(removed=True)
    new["src/portal.py"] = entry(DIG_B)
    verdict = _service_plan(old, new, before, _bind_service_view(after, new))
    assert verdict.selective and verdict.affected == ("portal",)


def test_added_dependency_is_owned_by_the_new_generation():
    old, before = _service_views(removed=True)
    new, after = _service_views()
    new["src/portal.py"] = entry(DIG_B)
    assert _service_plan(old, new, before, _bind_service_view(after, new)).affected == ("portal",)


def test_dependency_cycles_terminate_and_keep_transitive_owners():
    from dataclasses import replace
    old, view = _service_views(shared=True)
    view = replace(view, edges={**view.edges, "src/deep.py": ("src/web_helper.py",)})
    new = {**old, "src/deep.py": entry(DIG_B)}
    assert _service_plan(old, new, view, _bind_service_view(view, new)).affected == ("portal", "cast-agent")


@pytest.mark.parametrize("defect", ["missing", "stale", "dangling", "unknown", "unmapped"])
def test_incomplete_dependency_evidence_never_proves_selective_restart(defect):
    from dataclasses import replace
    import service_restart_scope as ss

    old, before = _service_views()
    new = {**old, "src/deep.py": entry(DIG_B)}
    after = _bind_service_view(before, new)
    if defect == "missing":
        after = None
    elif defect == "stale":
        after = before
    elif defect == "dangling":
        after = replace(after, edges={**after.edges, "src/deep.py": ("src/missing.py",)})
    elif defect == "unknown":
        after = replace(after, roots={**after.roots, "unrecognised": ("src/deep.py",)})
    else:
        new["data/unknown.dat"] = entry(DIG_B)
        after = _bind_service_view(after, new)
    verdict = _service_plan(old, new, before, after)
    assert not verdict.selective
    assert verdict.affected == ss.SERVICES


def test_version_only_and_docs_can_settle_without_dependency_inventory():
    before, after = VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode()
    old = {VERSION_PATH: entry(hashlib.sha256(before).hexdigest(), len(before)),
           "docs/readme.md": entry()}
    new = {VERSION_PATH: entry(hashlib.sha256(after).hexdigest(), len(after)),
           "docs/readme.md": entry(DIG_B)}
    verdict = _service_plan(old, new, None, None, before, after)
    assert verdict.affected == ()
    assert verdict.reason == "non_loaded_only"


def test_plan_never_uses_truncated_legacy_change_diagnostics():
    from dataclasses import replace
    old, before = _service_views(extra={f"src/z{i:03}.py": entry() for i in range(60)})
    paths = tuple(name for name in old if name.startswith("src/z"))
    edges = {**before.edges, **{path: () for path in paths}}
    edges["src/portal.py"] += paths[:-1]
    edges["src/cast-agent.py"] = paths[-1:]
    before = replace(before, edges=edges)
    new = {**old, **{name: entry(DIG_B) for name in paths}}
    verdict = _service_plan(old, new, before, _bind_service_view(before, new))
    assert verdict.affected == ("portal", "cast-agent")
    assert verdict.selective


def test_version_equivalence_requires_bytes_matching_both_manifests():
    import service_restart_scope as ss
    old = {VERSION_PATH: entry()}
    new = {VERSION_PATH: entry(DIG_B)}
    verdict = _service_plan(old, new, None, None, VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode())
    assert verdict.affected == ss.SERVICES
    assert not verdict.selective

@pytest.mark.parametrize("revert_cast", [False, True])
def test_mixed_loaded_generations_keep_deferred_cast_change_visible(revert_cast):
    import service_restart_scope as ss

    a, av = _service_views()
    b = {**a, "src/cast-agent.py": entry(DIG_B), "src/portal.py": entry(DIG_B)}
    bv = _bind_service_view(av, b)
    c = {**b, "src/deep.py": entry(DIG_B)}
    if revert_cast:
        c["src/cast-agent.py"] = a["src/cast-agent.py"]
    cv = _bind_service_view(av, c)
    loaded = {service: ss.LoadedBaseline(b, bv, lambda _: None)
              for service in ss.SERVICES}
    loaded["cast-agent"] = ss.LoadedBaseline(a, av, lambda _: None)
    result = ss.plan_loaded(loaded, c, new_view=cv, read_new=lambda _: None)
    assert result.affected == (("portal",) if revert_cast else ("portal", "cast-agent"))
    assert result.unproven == ()
    # A service already running C must not bounce again on the next attempt.
    loaded["portal"] = ss.LoadedBaseline(c, cv, lambda _: None)
    result = ss.plan_loaded(loaded, c, new_view=cv, read_new=lambda _: None)
    assert result.affected == (() if revert_cast else ("cast-agent",))


def test_mixed_scope_missing_and_stale_baselines_are_unproven_independently():
    import service_restart_scope as ss

    a, av = _service_views(shared=True)
    b = {**a, "src/deep.py": entry(DIG_B)}
    bv = _bind_service_view(av, b)
    loaded = {service: ss.LoadedBaseline(a, av, lambda _: None)
              for service in ss.SERVICES}
    del loaded["mesh"]
    loaded["cast-agent"] = ss.LoadedBaseline(a, bv, lambda _: None)
    result = ss.plan_loaded(loaded, b, new_view=bv, read_new=lambda _: None)
    assert result.affected == ("portal",)
    assert result.unproven == ("mesh", "cast-agent")


def test_mixed_scope_shared_dependency_and_invalid_candidate():
    import service_restart_scope as ss

    a, av = _service_views(shared=True)
    b = {**a, "src/deep.py": entry(DIG_B)}
    bv = _bind_service_view(av, b)
    loaded = {service: ss.LoadedBaseline(a, av, lambda _: None)
              for service in ss.SERVICES}
    assert ss.plan_loaded(loaded, b, new_view=bv, read_new=lambda _: None) == \
        ss.MixedServicePlan(("portal", "cast-agent"), ())
    assert ss.plan_loaded(loaded, a, new_view=av, read_new=lambda _: None) == \
        ss.MixedServicePlan((), ())
    assert ss.plan_loaded(loaded, {}, new_view=None, read_new=lambda _: None) == \
        ss.MixedServicePlan((), ss.SERVICES)


@pytest.mark.parametrize("side", ["old", "new"])
@pytest.mark.parametrize("defect", ["size", "digest"])
def test_identity_only_restart_requires_exact_version_manifest_bytes(side, defect):
    before, after = VERSION_OLD.encode(), VERSION_IDENTITY_NEW.encode()
    old = {VERSION_PATH: version_entry(before)}
    new = {VERSION_PATH: version_entry(after)}
    suspect = (old if side == "old" else new)[VERSION_PATH]
    if defect == "size":
        suspect["size"] += 1
    else:
        suspect["sha256"] = DIG_A
    verdict = classify(old, new, before, after)
    assert verdict.scope == rs.SCOPE_CORE
    assert verdict.reason == "version_bytes_mismatch"
    assert verdict.core_paths == (VERSION_PATH,)
