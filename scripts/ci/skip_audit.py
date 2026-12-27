#!/usr/bin/env python3
"""List every skip site under ``tests/``, group it by reason and ratchet the vague ones (#9223).

    python3 scripts/ci/skip_audit.py            # counts per group
    python3 scripts/ci/skip_audit.py --sites other
    python3 scripts/ci/skip_audit.py --write    # record docs/skip-baseline.json
"""
from __future__ import annotations

import argparse
import ast
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable
import json
from pathlib import Path
import re
import sys
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "docs" / "skip-baseline.json"
CALLS = {"skip", "skipif", "skipIf", "skipUnless", "skipTest", "SkipTest", "importorskip"}
GROUPS = ("platform", "missing tool", "missing display", "hardware", "flaky", "other")
RATCHETED = ("flaky", "other")
# Read in order: the first group whose pattern matches the reason and condition wins.
_PATTERNS = (
    ("flaky", r"flak|intermittent|unstable|unreliable|sometimes fails|timing[- ]sensitive"),
    ("hardware", r"hardware|real (tv|receiver|device|chromecast)|\bgpu\b|vaapi|nvenc|sound card"),
    ("missing display", r"\bdisplay\b|wayland|\bx11\b|\bgtk\b|pygobject|\bgi\b"),
    ("platform", r"posix|linux|windows|macos|darwin|win32|os\.name|sys\.platform|platform\.|/proc\b|"
                 r"symlink|symbolic link|hard ?link|fifo|named pipe|flock|fcntl|af_unix|unix |ipv6|"
                 r"o_nofollow|/dev/|127\.0\.0\.2|multicast|loopback|permission|filesystem|root user|non-root"),
    ("missing tool", r"node|ffmpeg|ffprobe|ffplay|chrom|playwright|\bgit\b|bash|\bgpg\b|openpgp|\bruff\b|"
                     r"tomllib|toml parser|bubblewrap|dbus|systemd|encoder|filter|packaging tools|"
                     r"not installed|is required|requires|unavailable|shutil\.which|find_spec|\bpython\b"),
)


# Text any skip site contains; product names such as "skip_intro" do not.
_MENTION = re.compile(r"mark\.skip|SkipTest|(?:skip|skipif|skipIf|skipUnless|skipTest|importorskip)\(")


def _mentions(text: str) -> bool:
    return "kip" in text and _MENTION.search(text) is not None  # "kip" test: much faster


class Site(NamedTuple):
    file: str
    line: int
    call: str
    condition: str
    reason: str
    group: str


def classify(call: str, condition: str, reason: str) -> str:
    text = f"{reason} {condition}".lower()
    for group, pattern in _PATTERNS:
        if re.search(pattern, text):
            return group
    return "missing tool" if call == "importorskip" else "other"


# A new top-level statement: not indented, not a closer, comment or continuation clause.
_BLOCK = re.compile(r"^(?!else\b|elif\b|except\b|finally\b)[^\s)\]}#]", re.M)
# Comments and strings, matched so that quotes inside one do not open another.
_QUOTED = re.compile(r'(?=[#"\'])(?:#[^\n]*|("{3}|\'{3})(?:\\.|[^\\])*?\1|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')', re.S)


def _blocks(source: str) -> list[tuple[int, str]]:
    """``(first line, text)`` of each top-level statement, decorators included."""
    inside = [match.span() for match in _QUOTED.finditer(source) if match.group(1)]
    cuts, spans, decorated = [0], iter(inside), False
    span = next(spans, None)
    for match in _BLOCK.finditer(source):
        at = match.start()
        while span and span[1] <= at:
            span = next(spans, None)
        if span and span[0] < at:
            continue
        if not decorated:
            cuts.append(at)
        decorated = match.group() == "@"
    cuts = sorted(set(cuts)) + [len(source)]
    line, blocks = 1, []
    for start, end in zip(cuts, cuts[1:]):
        blocks.append((line, source[start:end]))
        line += source.count("\n", start, end)
    return blocks


def _parse(source: str, name: str) -> tuple[list[tuple[int, ast.stmt]], Callable[[str], str | None]]:
    """The statements that mention a skip, and a lookup for the file's string constants.

    Parsing whole files costs several seconds across ``tests/``; a split that
    does not parse means the whole file is read.
    """
    blocks = _blocks(source)

    def constant(wanted: str) -> str | None:
        for _, text in blocks:
            if text.startswith(f"{wanted} = "):
                node = ast.parse(text).body[0]
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                    return str(node.value.value)
        return None

    try:
        chosen = [(first - 1, node) for first, text in blocks if _mentions(text)
                  for node in ast.parse(text, filename=name).body]
    except SyntaxError:
        chosen = [(0, node) for node in ast.parse(source, filename=name).body]
    return chosen, constant


def _sites(path: Path, name: str) -> list[Site]:
    source = path.read_text(encoding="utf-8")
    if not _mentions(source):
        return []
    statements, constant = _parse(source, name)

    def text(node: ast.expr | None) -> str:
        if node is None:
            return ""
        if isinstance(node, ast.Name):
            value = constant(node.id)
            if value is not None:
                return value
        if isinstance(node, ast.Constant):
            return str(node.value)
        return ast.unparse(node)

    found: list[Site] = []
    # Walk only the statements that mention a skip, so the ratchet stays fast.
    marked = [n for n, line in enumerate(source.split("\n"), 1) if _mentions(line)]
    offset = 0

    def relevant(node: ast.AST) -> bool:
        first = getattr(node, "lineno", None)
        if first is None:
            return True
        for decorator in getattr(node, "decorator_list", ()):
            first = min(first, decorator.lineno)
        at = bisect_left(marked, first + offset)
        return at < len(marked) and marked[at] <= node.end_lineno + offset

    called: set[ast.expr] = set()

    def visit(node: ast.AST, guard: str) -> None:
        if (isinstance(node, ast.Attribute) and node.attr == "skip" and node not in called
                and ast.unparse(node).endswith("mark.skip")):
            found.append(Site(name, node.lineno + offset, "skip", guard, "", "other"))
        if isinstance(node, ast.Call):
            called.add(node.func)
            func = node.func
            call = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            # "player.skip()" is product code, not a test being skipped.
            if call in CALLS and (call not in ("skip", "skipif")
                                  or ast.unparse(func).startswith(("skip", "pytest.", "unittest."))
                                  or ".mark." in ast.unparse(func)):
                condition, reason = guard, None
                if call in ("skipif", "skipIf", "skipUnless"):
                    condition = text(node.args[0]) if node.args else ""
                    reason = node.args[1] if len(node.args) > 1 else None
                elif node.args:
                    reason = node.args[0]
                for keyword in node.keywords:
                    if keyword.arg in ("reason", "msg"):
                        reason = keyword.value
                found.append(Site(name, node.lineno + offset, call, condition, text(reason),
                                  classify(call, condition, text(reason))))
        if isinstance(node, ast.If):
            guard = ast.unparse(node.test)
        elif isinstance(node, ast.ExceptHandler):
            guard = f"except {ast.unparse(node.type) if node.type else ''}"
        for child in ast.iter_child_nodes(node):
            if relevant(child):
                visit(child, guard)

    for offset, statement in statements:
        visit(statement, "")
    return found


def audit(root: Path = ROOT) -> list[Site]:
    return [site for path in sorted((root / "tests").rglob("*.py"))
            for site in _sites(path, path.relative_to(root).as_posix())]


def counts(sites: list[Site]) -> dict[str, int]:
    found = Counter(site.group for site in sites)
    return {group: found[group] for group in GROUPS}


def growth(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    return [f"{group} skips grew from {baseline[group]} to {current[group]}"
            for group in RATCHETED if current[group] > baseline[group]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="record the baseline")
    parser.add_argument("--sites", choices=GROUPS, help="list the sites of one group")
    args = parser.parse_args(argv)
    sites = audit()
    current = counts(sites)
    if args.write:
        BASELINE.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    if args.sites:
        for site in sites:
            if site.group == args.sites:
                print(f"{site.file}:{site.line}: {site.call} [{site.condition}] {site.reason}")
    else:
        print(json.dumps(current, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
