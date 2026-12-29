"""Ratchet (#2007): docs/GTK_DELETION_MANIFEST.md stays truthful while GTK is deleted.

The manifest is the exact inventory for the GTK removal (steps 4-7 of
docs/GTK_RETIREMENT.md). It is useless once it names something that is gone or
forgets something that is still there, so this test fails when:

* a ``GTK_RUNTIME`` module (tests/test_gtk_retirement.py) has no row in section A1,
  or an A1/A2 row names a module that no longer exists in ``src/``;
* a backticked repository path in the manifest does not exist (``new:path`` marks a
  planned file and is not checked; ``path:12-20`` line suffixes are stripped);
* a test file imports ``gi``, ``gi_lazy``, a doomed module or ``tests/gui_source`` and is
  not named in section B;
* a non-GTK module starts importing a module whose verdict is DELETE (shrink-only
  allowlist below: the outside importers that must be removed before the deletion).

A deletion PR therefore edits the manifest in the same change, which is the point.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

from test_gtk_retirement import GTK_RUNTIME

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs" / "GTK_DELETION_MANIFEST.md"
VERDICTS = {"DELETE", "MOVE-FIRST", "KEEP-EDIT"}

# Shrink-only: (importer, doomed module with verdict DELETE). Each pair is a blocker that
# the move-first PRs (manifest section E, PR 2) remove; nothing new may join.
ALLOWED_OUTSIDE_IMPORTERS: frozenset[tuple[str, str]] = frozenset()

_ROOT_FILES = {"sc.py", "AGENTS.md", "CLAUDE.md", "README.md", "pyproject.toml", "setup.py"}
_PREFIXES = ("src/", "tests/", "scripts/", "setup/", "packaging/", ".github/", "docs/")


def _text() -> str:
    return MANIFEST.read_text(encoding="utf-8")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _section_rows(heading: str) -> list[list[str]]:
    """Table rows under the first heading that starts with *heading*, until the next heading."""
    rows: list[list[str]] = []
    inside = False
    for line in _text().splitlines():
        if line.startswith("#"):
            inside = line.startswith(heading)
            continue
        if inside and line.startswith("| `"):
            rows.append(_cells(line))
    return rows


def _module(cell: str) -> str:
    return cell.strip("`")


def _a1() -> dict[str, str]:
    return {_module(row[0]): row[2] for row in _section_rows("### A1")}


def test_manifest_exists_and_is_linked_from_the_plan():
    assert MANIFEST.is_file()
    assert "GTK_DELETION_MANIFEST.md" in (ROOT / "docs" / "GTK_RETIREMENT.md").read_text(encoding="utf-8")


def test_every_gtk_runtime_module_has_a_manifest_row():
    rows = _a1()
    missing = sorted(set(GTK_RUNTIME) - set(rows))
    assert not missing, (
        f"GTK_RUNTIME modules missing from docs/GTK_DELETION_MANIFEST.md section A1: {missing}. "
        "Add a row with a verdict (DELETE, MOVE-FIRST or KEEP-EDIT) and what moves where.")
    bad = {name: verdict for name, verdict in rows.items() if verdict not in VERDICTS}
    assert not bad, f"A1 verdicts must be one of {sorted(VERDICTS)}: {bad}"


def test_manifest_rows_name_modules_that_still_exist():
    gone = sorted(name for heading in ("### A1", "### A2") for name in
                  (_module(row[0]) for row in _section_rows(heading))
                  if not (ROOT / "src" / f"{name}.py").is_file())
    assert not gone, (
        f"docs/GTK_DELETION_MANIFEST.md rows name deleted modules: {gone}. Remove the row in the "
        "same PR that deletes the module (and drop it from tests/test_gtk_retirement.py).")


def test_manifest_paths_exist():
    missing: list[str] = []
    for token in sorted(set(re.findall(r"`([^`\s]+)`", _text()))):
        if token.startswith("new:") or any(ch in token for ch in "*<>{}$="):
            continue
        path = token.split("::", 1)[0]
        path = re.sub(r":[\d,\- ]+$", "", path)
        if path not in _ROOT_FILES and not path.startswith(_PREFIXES):
            continue
        if not (ROOT / path).exists():
            missing.append(token)
    assert not missing, (
        f"docs/GTK_DELETION_MANIFEST.md names paths that do not exist: {missing}. Update the "
        "manifest in the PR that deleted or renamed them.")


def _listed_test_files() -> set[str]:
    return {token for token in re.findall(r"`(tests/[\w./-]+\.py)`", _text())}


def test_the_cutover_risk_names_every_user_of_the_surviving_cast_path_helpers():
    """#10370: these helpers outlive the GUI text in gui_source, so the cutover must know who needs them."""
    risk = _text().split("## F. Risks", 1)[1]
    helpers = re.compile(r"^from gui_source import .*\b(?:cast_path_helpers|unsupplied_cast_path_names)\b", re.M)
    users = [path.relative_to(ROOT).as_posix() for path in sorted((ROOT / "tests").rglob("test_*.py"))
             if helpers.search(path.read_text(encoding="utf-8", errors="replace"))]
    assert users, "the helpers have no users left: drop the note from section F, risk 1"
    unnamed = [name for name in users if f"`{name}`" not in risk]
    assert not unnamed, f"name these in docs/GTK_DELETION_MANIFEST.md section F, risk 1: {unnamed}"


def test_every_test_touching_gtk_is_listed_in_section_b():
    names = sorted(GTK_RUNTIME | {"gi_lazy"})
    imports = re.compile(r"^\s*(?:from|import)\s+(?:gi|gui_source|" + "|".join(names) + r")\b", re.M)
    skips = re.compile(r"importorskip\(\s*[\"']gi\b")
    listed = _listed_test_files()
    unlisted = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if path.name == Path(__file__).name or rel in listed:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if imports.search(text) or skips.search(text):
            unlisted.append(rel)
    assert not unlisted, (
        f"tests that import gi, a doomed module or gui_source but are not in "
        f"docs/GTK_DELETION_MANIFEST.md section B: {unlisted}. Classify them (DELETE, PORT, KEEP-EDIT).")


def _may_import_doomed(source: str, doomed: set[str]) -> bool:
    """Cheap prefilter: AST-parse only files whose import statements name a doomed module."""
    if not doomed:
        return False
    names = "(?:" + "|".join(re.escape(name) for name in sorted(doomed)) + ")"
    logical = source.replace("\\\n", "")
    mention = re.compile(r"^\s*from\s+" + names + r"(?:\.[A-Za-z_]\w*)*\s+import\b|"
                         r"^\s*import\b[^\n]*\b" + names + r"\b", re.M)
    return mention.search(logical) is not None


def _outside_importers(doomed: set[str]) -> set[tuple[str, str]]:
    if not doomed:
        return set()
    found: set[tuple[str, str]] = set()
    files = [*(ROOT / "src").glob("*.py"), *(ROOT / "setup").rglob("*.py"),
             *(ROOT / "scripts").rglob("*.py"), ROOT / "sc.py"]
    for path in files:
        if path.stem in GTK_RUNTIME or path.stem == "gi_lazy":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if not _may_import_doomed(text, doomed):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            elif isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            else:
                continue
            found.update((path.relative_to(ROOT).as_posix(), name) for name in names if name in doomed)
    return found


def test_no_new_non_gtk_module_imports_a_module_marked_delete():
    doomed = {name for name, verdict in _a1().items() if verdict == "DELETE"}
    found = _outside_importers(doomed)
    added = sorted(found - ALLOWED_OUTSIDE_IMPORTERS)
    assert not added, (
        f"new importer of a module the manifest marks DELETE: {added}. GTK-only work is frozen "
        "(#2007): move the logic into a GTK-free module, or change the verdict in the manifest.")
    stale = sorted(pair for pair in ALLOWED_OUTSIDE_IMPORTERS - found)
    assert not stale, (
        f"{stale} no longer import a DELETE module: remove them from ALLOWED_OUTSIDE_IMPORTERS "
        "so the ratchet keeps the progress.")


def test_import_prefilter_finds_direct_and_continued_imports_only():
    doomed = {"cast_control", "cast_ui"}
    assert _may_import_doomed("from cast_control.path import main", doomed)
    assert _may_import_doomed("import helper, cast_ui as ui", doomed)
    assert _may_import_doomed("import helper, \\\ncast_control", doomed)
    assert not _may_import_doomed("from surviving_module import cast_control", doomed)
    assert not _may_import_doomed("# import cast_control\nvalue = 'cast_ui'", doomed)
    assert not _may_import_doomed("from cast_control import main", set())
