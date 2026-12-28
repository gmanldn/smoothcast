#!/usr/bin/env python3
"""Small, deterministic agent-context router. Pure stdlib; never starts GTK.

Usage:
    python3 scripts/agent_context.py list
    python3 scripts/agent_context.py skills
    python3 scripts/agent_context.py route src/cast_av.py subtitles
    python3 scripts/agent_context.py read architecture
    python3 scripts/agent_context.py symbols cast_queue --max-bytes 6000

The default output is a short navigation hint, not the entire handbook.
Read an individual guide only when needed. Never silently truncate a guide.
`symbols` ranks tracked Python definitions for targeted navigation; its
references are best-effort and its output is bounded in UTF-8 bytes, so the
source remains authoritative and no complete call graph is claimed.
"""
from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
HANDBOOK = ROOT / "docs" / "agents"
TOPICS = {
    "workflow": (
        "Issue ownership, worktrees, commits and releases",
        ("issue", "issues", "ticket", "tickets", "backlog", "pr", "pull",
         "branch", "worktree", "workflow", "merge", "version",
         "release", "git", "status"),
    ),
    "testing": (
        "Headless tests, CI, Xvfb and device safety",
        ("test", "tests", "testing", "pytest", "unittest", "ci", "action",
         "xvfb", "gui smoke", "focus", "display", "regression", "verify"),
    ),
    "architecture": (
        "Module map for playback, GTK, DLNA, subtitles and setup",
        ("src/", "setup/", "cast_", "stream", "streamer", "streaming",
         "media", "dlna", "subtitle", "subtitles", "receiver", "preview",
         "ffmpeg", "sound", "audio", "gtk", "playback", "queue",
         "widget", "device", ".py"),
    ),
    "efficiency": (
        "Caveman, Ponytail and context/tool-output discipline",
        ("token", "tokens", "context", "agent", "agents", "caveman",
         "ponytail", "prompt", "cost", "budget", "compact",
         "compression", "efficiency"),
    ),
}
MAX_HINT_CHARS = 1500
MAX_READ_CHARS = 9000

# Token-discipline skills are bundled with the checkout, not installed from a
# plugin: both agents and humans get the same files from every worktree.
SKILLS = {
    "caveman": (".kilo/skills/caveman/SKILL.md",
                "terse factual reports; keep every safety detail"),
    "ponytail": (".kilo/skills/ponytail/SKILL.md",
                 "smallest complete diff; reuse before adding"),
}


_PATH_MARKERS = {"src/", "setup/", "cast_", ".py"}


def _term_count(query: str, term: str) -> int:
    """Keep source-path markers, but match ordinary words only as whole terms.

    The legacy substring rule interpreted the PR keyword inside 'preview',
    'improve' and 'problem' as a workflow request.
    """
    if term in _PATH_MARKERS:
        return query.count(term)
    return len(re.findall(
        rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])", query
    ))


def route(words: list[str]) -> list[str]:
    """Rank task-specific guides without broad substring false matches."""
    query = " ".join(words).lower()
    if not query.strip():
        return []
    scores = {
        name: sum(_term_count(query, term) for term in terms)
        for name, (_, terms) in TOPICS.items()
    }
    # An explicit handbook path is a stronger signal than other query words.
    for name in TOPICS:
        if f"docs/agents/{name}.md" in query:
            scores[name] += 4
    return [name for name in sorted(scores, key=lambda k: (-scores[k], k))
            if scores[name] > 0]


def guide(name: str) -> Path:
    if name not in TOPICS:
        raise ValueError(f"Unknown topic: {name}")
    return HANDBOOK / f"{name}.md"


def list_topics() -> str:
    return "\n".join(
        [f"{name:13} {desc} — docs/agents/{name}.md"
         for name, (desc, _) in TOPICS.items()]
        + ["skills       " + ", ".join(SKILLS)
           + " — .kilo/skills/<name>/SKILL.md"]
    )


def skills_list() -> str:
    """Print the bundled token-discipline skills without reading them."""
    return "\n".join(
        f"{name:9} {path} — {purpose}"
        for name, (path, purpose) in SKILLS.items()
    )


def related_invariants(words: list[str]) -> str:
    """Annotate a relevant source path from the sole invariant matrix authority."""
    paths = set(re.findall(r"src/[a-z0-9_]+\.py", " ".join(words).lower()))
    if not paths:
        return ""
    identifiers = []
    try:
        with (ROOT / "docs" / "INVARIANTS.md").open(encoding="utf-8") as manifest:
            for line in manifest:
                if not line.startswith("| INV-"):
                    continue
                parts = [value.strip() for value in line.strip().strip("|").split("|")]
                if len(parts) == 4 and parts[2].lower() in paths:
                    identifiers.append(parts[0])
    except OSError:
        return ""
    return (" Guarding invariants: " + ", ".join(identifiers)
            + " (docs/INVARIANTS.md)." if identifiers else "")


SYMBOL_ROOTS = ("src", "setup", "scripts")
SYMBOL_EXCLUDED_DIRS = frozenset({
    "__pycache__", ".git", ".venv", "venv", "node_modules", "build", "dist",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "vendor",
})
SYMBOL_MAX_FILE_BYTES = 1_000_000
SYMBOL_MAX_CALLS = 8
SYMBOL_DEFAULT_BYTES = 3000
SYMBOL_MIN_BYTES = 200


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Subscript):
        return _dotted(node.value)
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return "?"


def _signature(node: ast.AST) -> str:
    """One concise definition line; the source remains the exact authority."""
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(_dotted(base) for base in node.bases[:3])
        text = f"class {node.name}({bases})" if bases else f"class {node.name}"
    else:
        parts = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args)]
        if node.args.vararg:
            parts.append("*" + node.args.vararg.arg)
        elif node.args.kwonlyargs:
            parts.append("*")
        parts.extend(arg.arg for arg in node.args.kwonlyargs)
        if node.args.kwarg:
            parts.append("**" + node.args.kwarg.arg)
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        text = f"{prefix} {node.name}({', '.join(parts)})"
    return text[:120] + ("..." if len(text) > 120 else "")


def _calls(node: ast.AST) -> list[str]:
    """Best-effort call targets in one definition, never a full call graph.

    Nested definitions are pruned so a large class stays linear instead of
    walking every method once per enclosing symbol.
    """
    names = set()

    def visit(current: ast.AST) -> None:
        for child in ast.iter_child_nodes(current):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call):
                target = child.func
                if isinstance(target, ast.Name):
                    names.add(target.id)
                elif isinstance(target, ast.Attribute):
                    names.add(target.attr)
            visit(child)

    visit(node)
    return sorted(names)[:SYMBOL_MAX_CALLS]


def _collect_symbols(node: ast.AST, prefix: str, path: str, out: list[dict],
                     *, with_calls: bool) -> None:
    """Record classes, functions and nested definitions with stable names."""
    for child in getattr(node, "body", []):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbol = f"{prefix}{child.name}"
            out.append({
                "path": path,
                "symbol": symbol,
                "kind": "class" if isinstance(child, ast.ClassDef) else "def",
                "start": child.lineno,
                "end": child.end_lineno or child.lineno,
                "signature": _signature(child),
                "calls": ([] if isinstance(child, ast.ClassDef) or not with_calls
                          else _calls(child)),
            })
            _collect_symbols(child, symbol + ".", path, out, with_calls=with_calls)


def _symbol_entries(tree: ast.AST, path: str, *, with_calls: bool) -> list[dict]:
    entries: list[dict] = []
    _collect_symbols(tree, "", path, entries, with_calls=with_calls)
    return entries


def _symbols_of_file(source: str, path: str, *, with_calls: bool) -> list[dict]:
    """Parse one file into entries; calls are opt-in to keep the index linear."""
    return _symbol_entries(ast.parse(source, filename=path), path, with_calls=with_calls)


def _calls_for(entry: dict, root: Path) -> list[str]:
    """Lazily resolve call hints for one displayed match, never a full graph."""
    try:
        source = (root / entry["path"]).read_text(encoding="utf-8")
        entries = _symbols_of_file(source, entry["path"], with_calls=True)
    except (OSError, SyntaxError, UnicodeError, ValueError):
        return []
    for candidate in entries:
        if candidate["symbol"] == entry["symbol"] and candidate["start"] == entry["start"]:
            return candidate["calls"]
    return []


def _top_imports(tree: ast.Module) -> list[str]:
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.extend(alias.name.rsplit(".", 1)[-1] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.extend(alias.asname or alias.name for alias in node.names)
    return sorted(set(names))


def _symbol_files(root: Path) -> list[Path]:
    """Tracked-style Python files under the source roots, symlinks excluded."""
    resolved = root.resolve()
    found: dict[str, Path] = {}
    for base in SYMBOL_ROOTS:
        folder = root / base
        if not folder.is_dir():
            continue
        for path in folder.rglob("*.py"):
            relative = path.relative_to(root)
            if any(part in SYMBOL_EXCLUDED_DIRS or part.startswith(".") for part in relative.parts):
                continue
            if path.is_symlink():
                continue
            try:
                if not path.resolve().is_relative_to(resolved):
                    continue
            except OSError:
                continue
            found[str(relative)] = path
    return [found[key] for key in sorted(found)]


def build_symbol_index(root: Path | None = None) -> dict:
    """Parse the source roots into a deterministic symbol index.

    Built fresh on every call: no cache can serve stale line numbers after an
    edit or delete. Unreadable, oversize and syntactically broken files are
    skipped and counted rather than guessed at.
    """
    root = root or ROOT
    entries: list[dict] = []
    imports: dict[str, list[str]] = {}
    skipped = 0
    for path in _symbol_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            if path.stat().st_size > SYMBOL_MAX_FILE_BYTES:
                skipped += 1
                continue
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative)
        except (OSError, SyntaxError, UnicodeError, ValueError):
            skipped += 1
            continue
        imports[relative] = _top_imports(tree)
        entries.extend(_symbol_entries(tree, relative, with_calls=False))
    entries.sort(key=lambda entry: (entry["path"], entry["start"], entry["symbol"]))
    return {"entries": entries, "imports": imports, "skipped": skipped, "root": root}


def _query_bounds(query: str, max_bytes: int) -> str:
    needle = query.strip()
    if not needle:
        raise ValueError("symbol query must not be empty")
    if max_bytes < SYMBOL_MIN_BYTES:
        raise ValueError(f"max-bytes must be at least {SYMBOL_MIN_BYTES}")
    return needle


def symbols_report(query: str, root: Path | None = None,
                   max_bytes: int = SYMBOL_DEFAULT_BYTES) -> str:
    """Validate first, then index and render; malformed queries never scan."""
    needle = _query_bounds(query, max_bytes)
    return render_symbols(search_symbols(needle, build_symbol_index(root), max_bytes))


def search_symbols(query: str, index: dict, max_bytes: int = SYMBOL_DEFAULT_BYTES) -> dict:
    """Rank exact symbols first, then paths, then import proximity."""
    needle = _query_bounds(query, max_bytes).lower()
    ranked = []
    for entry in index["entries"]:
        symbol = entry["symbol"].lower()
        if symbol == needle:
            score = 0
        elif symbol.rsplit(".", 1)[-1] == needle:
            score = 1
        elif needle in symbol:
            score = 2
        elif needle in entry["path"].lower():
            score = 3
        elif any(needle in name.lower()
                 for name in index["imports"].get(entry["path"], [])):
            score = 4
        else:
            continue
        ranked.append((score, entry))
    ranked.sort(key=lambda item: (item[0], item[1]["path"], item[1]["start"]))
    return {"query": query, "total": len(ranked), "ranked": ranked,
            "skipped": index["skipped"], "max_bytes": max_bytes, "index": index}


def _symbol_line(entry: dict) -> str:
    leaf = entry["symbol"].rsplit(".", 1)[-1]
    signature = entry["signature"].replace(
        f"{entry['kind']} {leaf}", f"{entry['kind']} {entry['symbol']}", 1)
    return f"{entry['path']}:{entry['start']}-{entry['end']}  {signature}"


def render_symbols(result: dict) -> str:
    """Pack ranked ranges first; resolve call hints only for visible matches."""
    total, budget = result["total"], result["max_bytes"]
    root = result["index"]["root"]
    head = (f"# symbols {result['query'][:60]!r}: {total} match(es); "
            "references are approximate, source is authoritative")

    def footer(omitted: int) -> str:
        foot = (f"# omitted {omitted} of {total}; inspect with rg -n "
                "or read the listed line ranges")
        if result["skipped"]:
            foot += f"; {result['skipped']} file(s) unindexed"
        return foot

    def size(line: str) -> int:
        return len(line.encode("utf-8")) + 1

    # Reserve the longest footer before selecting rows. A very long query
    # must not crowd out omission/error accounting at the minimum budget.
    if size(head) + size(footer(total)) > budget:
        head = f"# symbols: {total} match(es); references approximate"
    used = size(head) + size(footer(total))
    lines, selected = [], []
    for _score, entry in result["ranked"]:
        line = _symbol_line(entry)
        cost = size(line)
        if used + cost > budget:
            break
        lines.append(line)
        selected.append(entry)
        used += cost

    # Spend remaining space on useful call hints, never on hidden rows.
    for i, entry in enumerate(selected):
        if entry["kind"] != "def" or budget - used < len("  calls: x"):
            continue
        calls = _calls_for(entry, root)
        if calls:
            hint = "  calls: " + ", ".join(calls)
            cost = len(hint.encode("utf-8"))
            if used + cost <= budget:
                lines[i] += hint
                used += cost
    return "\n".join([head, *lines, footer(total - len(lines))]) + "\n"


def route_hint(words: list[str]) -> str:
    matches = route(words)
    if not matches:
        return ("No confident route. Read docs/agents/README.md, then search "
                "symbols/files narrowly; do not load the entire archive.")
    first = matches[0]
    suffix = "; also consider " + ", ".join(matches[1:3]) if len(matches) > 1 else ""
    hint = (f"Read docs/agents/{first}.md for "
            f"{TOPICS[first][0].lower()}{suffix}. "
            "Open only task-relevant source ranges and direct callers."
            + related_invariants(words))
    if first == "efficiency":
        hint += (" Apply .kilo/skills/ponytail/SKILL.md for the smallest "
                 "complete diff and .kilo/skills/caveman/SKILL.md for terse "
                 "evidence; see docs/agents/efficiency.md for precedence.")
    return hint


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="Show brief topic map")
    sub.add_parser("skills", help="Show bundled token-discipline skills")
    lookup = sub.add_parser("route", help="Select a task-specific guide")
    lookup.add_argument("query", nargs="+", help="Paths or task keywords")
    read = sub.add_parser("read", help="Print one guide, never all docs")
    read.add_argument("topic", choices=sorted(TOPICS))
    symbols = sub.add_parser("symbols", help="Rank tracked Python symbols for targeted navigation")
    symbols.add_argument("query", help="Symbol, method, path fragment or called name")
    symbols.add_argument("--max-bytes", type=int, default=SYMBOL_DEFAULT_BYTES,
                         help="UTF-8 byte budget for the whole report (not tokens)")
    args = parser.parse_args(argv)

    if args.command == "list":
        output = list_topics()
    elif args.command == "skills":
        output = skills_list()
    elif args.command == "route":
        output = route_hint(args.query)
        if len(output) > MAX_HINT_CHARS:
            print("Navigation hint too long; narrow your search.", file=sys.stderr)
            return 2
    elif args.command == "symbols":
        try:
            output = symbols_report(args.query, max_bytes=args.max_bytes)
        except ValueError as exc:
            print(f"symbols: {exc}", file=sys.stderr)
            return 2
    else:
        path = guide(args.topic)
        try:
            output = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"Unable to read {path}: {exc}", file=sys.stderr)
            return 2
        if len(output) > MAX_READ_CHARS:
            print(f"Guide exceeds {MAX_READ_CHARS} characters: {path}. "
                  "Read a targeted section; refusing lossy truncation.",
                  file=sys.stderr)
            return 2
    # The symbols renderer already includes its budgeted trailing newline.
    print(output, end="" if args.command == "symbols" else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
