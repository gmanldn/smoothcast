"""The client-coherence matrix is an index of real, CI-wired gates (#630).

``docs/CLIENT_COHERENCE.md`` is the epic's single evidence page. These tests keep
it honest: a cited guard file or node that no longer exists, a `partial`, `gap`,
`manual` or `isolated` row without a ticket, a status outside the vocabulary, a
row without a bound, a cited gate that no workflow runs, or a silently deleted
property all fail here. No GTK, no receiver, no network.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "CLIENT_COHERENCE.md"
WORKFLOWS = ROOT / ".github" / "workflows"

STATUSES = {"present", "partial", "gap", "manual", "isolated"}
UNFINISHED = {"partial", "gap", "manual", "isolated"}
AUTOMATED = {"present", "partial"}
SURFACES = {"desktop", "web", "mpris", "cli", "receiver"}

# Ratchet: these properties must stay listed. Adding a row needs no edit here;
# deleting one does, which is the point.
REQUIRED = {
    "Action set parity",
    "Desktop state ⇄ web snapshot",
    "Browser affordances ⇄ desktop markers",
    "Snapshot publication",
    "Replayable room events",
    "Multi-client conformance",
    "Out-of-band changes reach every client",
    "Receiver capabilities drive remote affordances",
    "Buffering and recovery visible on every remote",
    "Web control latency",
    "Cross-surface freshness",
    "Native interaction budget",
    "UI-thread jank detection",
    "Desktop queue at 1,000+ items",
    "Real-hardware coherence",
}

_ROW = re.compile(
    r"^\| (?P<property>[^|]+) \| (?P<surfaces>[^|]+) \| (?P<bound>[^|]+) "
    r"\| (?P<guard>[^|]+) \| (?P<status>[^|]+) \|$")
_STATUS = re.compile(r"^(?P<name>[a-z]+)(?: \((?P<ticket>#\d+)\))?$")
_SEPARATORS = ("⇄", "→")


def _matrix_rows() -> list[dict[str, str]]:
    """Rows of the single matrix table, keyed by header name."""
    text = DOC.read_text(encoding="utf-8")
    section = text.split("\n## Matrix", 1)[1].split("\n## ", 1)[0]
    matched = [match.groupdict() for match in
               (_ROW.match(line.strip()) for line in section.splitlines()) if match]
    rows = []
    for index, raw in enumerate(matched):
        row = {name: value.strip() for name, value in raw.items()}
        if index == 0 or set(row["property"]) <= {"-", " "}:  # header and rule rows
            continue
        rows.append(row)
    return rows


ROWS = _matrix_rows()


def _defined_names(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    return {node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _guard_tokens(row: dict[str, str]) -> list[str]:
    return [token.strip() for token in row["guard"].split(",") if token.strip()]


def _workflow_text() -> str:
    return "\n".join(path.read_text(encoding="utf-8")
                     for path in sorted(WORKFLOWS.glob("*")) if path.is_file())


def test_the_matrix_is_present_and_parses():
    assert DOC.is_file(), "docs/CLIENT_COHERENCE.md is the #630 evidence page"
    assert len(ROWS) >= len(REQUIRED), "the matrix lost rows"


def test_every_required_property_is_still_listed():
    listed = {row["property"] for row in ROWS}
    assert REQUIRED <= listed, f"missing properties: {sorted(REQUIRED - listed)}"


@pytest.mark.parametrize("row", ROWS, ids=[row["property"] for row in ROWS])
def test_each_row_has_a_bound_surfaces_and_a_known_status(row):
    for field in ("property", "surfaces", "bound", "guard", "status"):
        assert row[field], f"{row['property']}: empty {field}"
    tokens = [token.strip() for token in re.split("|".join(_SEPARATORS), row["surfaces"])]
    assert tokens and all(token in SURFACES for token in tokens), \
        f"{row['property']}: unknown surface in {row['surfaces']!r}"
    status = _STATUS.match(row["status"])
    assert status, f"{row['property']}: unparsable status {row['status']!r}"
    assert status.group("name") in STATUSES, \
        f"{row['property']}: status {status.group('name')!r} is not one of {sorted(STATUSES)}"
    if status.group("name") in UNFINISHED:
        assert status.group("ticket"), \
            f"{row['property']}: a {status.group('name')} row must name its owning ticket"
    if "none" in _guard_tokens(row):
        assert _guard_tokens(row) == ["none"], \
            f"{row['property']}: 'none' cannot sit beside real guards"
        assert status.group("name") in {"gap", "manual", "isolated"}, \
            f"{row['property']}: 'none' is only allowed for an uncovered row"


@pytest.mark.parametrize("row", ROWS, ids=[row["property"] for row in ROWS])
def test_every_cited_guard_exists_with_the_named_node(row):
    for token in _guard_tokens(row):
        if token == "none":
            continue
        path, *qualifiers = token.split("::")
        assert path.startswith("tests/"), f"{row['property']}: {path} is not a test path"
        target = ROOT / path
        assert target.is_file(), f"{row['property']}: cited guard {path} does not exist"
        defined = _defined_names(target)
        for qualifier in qualifiers:
            assert qualifier in defined, \
                f"{row['property']}: {qualifier!r} is not defined in {path}"


@pytest.mark.parametrize("row", ROWS, ids=[row["property"] for row in ROWS])
def test_every_cited_gate_is_wired_into_a_ci_job(row):
    status = _STATUS.match(row["status"]).group("name")
    if status not in AUTOMATED:
        return  # gap/manual/isolated rows are declared uncovered on purpose
    text = _workflow_text()
    for token in _guard_tokens(row):
        if token == "none":  # rejected by the status test; keeps this one total
            continue
        path = token.split("::")[0]
        parent = Path(path).parent.as_posix()  # workflows spell paths with "/" on every OS
        candidates = [path] + ([parent] if parent not in (".", "tests") else [])
        assert any(candidate in text for candidate in candidates), (
            f"{row['property']}: {path} is cited as an automated gate but no workflow "
            "under .github/workflows/ runs it")


def test_the_index_is_referenced_from_the_entry_documents():
    for name in ("docs/RELIABILITY.md", "docs/agents/README.md"):
        body = (ROOT / name).read_text(encoding="utf-8")
        assert "CLIENT_COHERENCE.md" in body, f"{name} does not reference the coherence index"
