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
GROUPS = ("platform", "missing tool", "missing display", "hardware", "flaky", "opt-in", "other")
RATCHETED = ("flaky", "other")
# Read in order: the first group whose pattern matches the reason and condition wins.
_PATTERNS = (
    ("flaky", r"flak|intermittent|unstable|unreliable|sometimes fails|timing[- ]sensitive"),
    ("hardware", r"hardware|real (tv|receiver|device|chromecast)|receiver on the lan|\bgpu\b|vaapi|nvenc|sound card"),
    ("missing display", r"\bdisplay\b|wayland|\bx11\b|\bgtk\b|pygobject|\bgi\b"),
    ("platform", r"posix|linux|windows|macos|darwin|win32|os\.name|sys\.platform|platform\.|/proc\b|"
                 r"symlink|symbolic link|hard ?link|fifo|named pipe|flock|fcntl|af_unix|unix |ipv6|"
                 r"o_nofollow|/dev/|127\.0\.0\.2|multicast|loopback|permission|filesystem|root user|non-root"),
    ("missing tool", r"node|ffmpeg|ffprobe|ffplay|gmediarender|chrom|playwright|\bgit\b|bash|\bgpg\b|openpgp|\bruff\b|"
                     r"tomllib|toml parser|bubblewrap|dbus|systemd|encoder|filter|packaging tools|"
                     r"not installed|is required|requires|unavailable|shutil\.which|find_spec|\bpython\b|"
                     r"no readable revision|cannot be imported|cannot build fixture|lacks \d+-bit support|"
                     r"shallow (?:git )?(?:checkout|clone)|checkout.{0,40}too shallow"),
)
_OPT_IN = re.compile(
    r"\bopt[-_ ]?in\b|smoothcast_(?:perf|browser_smoke|scale_tests|mesh_model|link_live_fixtures|"
    r"peer_native_test|deb_lifecycle|test_priority|property_scale)\b")


# Text any skip site contains; product names such as "skip_intro" do not.
# Every form starts at "kip" because a pattern with a fixed start searches many times faster.
_MENTION = re.compile(r"kip(?:(?<=mark\.skip)|(?<=Skip)Test|(?<=skip)(?:if|If|Unless|Test)?\()")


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
    if call == "importorskip":
        return "missing tool"
    return "opt-in" if _OPT_IN.search(text) else "other"


# A new top-level statement: not indented, not a closer, comment or continuation clause.
_BLOCK = re.compile(r"^(?!else\b|elif\b|except\b|finally\b)[^\s)\]}#]", re.M)
# Comments and strings, matched so that quotes inside one do not open another.
_QUOTED = re.compile(
    r'''#[^\n]*|"""([^"\\]*(?:(?:\\.|"(?!""))[^"\\]*)*)"""|'{3}([^'\\]*(?:(?:\\.|'(?!''))[^'\\]*)*)'{3}'''
    r"""|"[^"\\\n]*(?:\\.[^"\\\n]*)*"|'[^'\\\n]*(?:\\.[^'\\\n]*)*'""", re.S)


_TRIPLE = re.compile(r'"""|\'\'\'')
_SIMPLE = re.compile(r"\"[^\"\\]*\"|'[^'\\]*'")  # a whole one-line string
_HEADER = re.compile(r"^(?:async +)?(?:def|class) ", re.M)


def _triple_quoted(source: str) -> list[tuple[int, int]]:
    """The spans of triple-quoted strings. Reads the file quote by quote only when it has to."""
    spans, opened, kind = [], -1, ""
    for match in _TRIPLE.finditer(source):
        at = match.start()
        if opened < 0:
            before = _SIMPLE.sub("", source[source.rfind("\n", 0, at) + 1:at])
            if any(mark in before for mark in "#\"\'\\"):  # perhaps in a comment or another string
                break
            opened, kind = at, match.group()
        elif match.group() == kind:
            if source[at - 1] == "\\" or source[at + 3:at + 4] == kind[0]:
                break
            spans.append((opened, at + 3))
            opened = -1
    else:
        if opened < 0:
            return spans
    return [match.span() for match in _QUOTED.finditer(source) if match.lastindex]


def _statement(source: str, quoted: list[tuple[int, int]], at: int) -> tuple[int, int]:
    """Where the top-level statement around *at* starts and ends, decorators included."""
    def begins(line: int) -> bool:
        if not _BLOCK.match(source, line):
            return False
        before = bisect_left(quoted, (line, 0)) - 1
        return before < 0 or quoted[before][1] <= line

    def previous(line: int) -> int:
        while line > 0:
            line = source.rfind("\n", 0, line - 1) + 1
            if begins(line):
                break
        return line

    def following(line: int) -> int:
        match = _BLOCK.search(source, line + 1)
        while match and not begins(match.start()):
            match = _BLOCK.search(source, match.start() + 1)
        return match.start() if match else len(source)

    start = source.rfind("\n", 0, at) + 1
    if not begins(start):
        start = previous(start)
    while start and source[above := previous(start)] == "@":
        start = above
    last = start
    while source.startswith("@", last):
        last = following(last)
    return start, following(last)


def _parse(source: str, name: str, found: list[int]) -> tuple[list[tuple[int, ast.stmt]], Callable[[str], str | None]]:
    """The statements that mention a skip, and a lookup for the file's string constants.

    Parsing or even splitting whole files costs seconds across ``tests/``; a statement
    that does not parse on its own means the whole file is read.
    """
    quoted = _triple_quoted(source)

    def constant(wanted: str) -> str | None:
        for match in re.finditer(rf"^{re.escape(wanted)} = ", source, re.M):
            start, end = _statement(source, quoted, match.start())
            if start == match.start():
                node = ast.parse(source[start:end]).body[0]
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                    return str(node.value.value)
        return None

    def needed(start: int, end: int) -> str:
        """A decorated statement without its body, when only the decorators mention a skip."""
        text = source[start:end]
        header = _HEADER.search(text) if text.startswith("@") else None
        if header is None or bisect_left(found, start + header.start()) < bisect_left(found, end):
            return text
        return text[:header.start()] + "def _(): pass"

    chosen, end = [], 0
    try:
        for at in found:
            if at >= end:
                start, end = _statement(source, quoted, at)
                first = source.count("\n", 0, start)
                chosen += [(first, node) for node in ast.parse(needed(start, end), filename=name).body]
    except SyntaxError:
        chosen = [(0, node) for node in ast.parse(source, filename=name).body]
    return chosen, constant


def _sites(path: Path, name: str) -> list[Site]:
    raw = path.read_bytes()
    if b"kip" not in raw:
        return []
    source = raw.decode("utf-8").replace("\r\n", "\n")
    mentions = [match.start() for match in _MENTION.finditer(source)]
    if not mentions:
        return []
    statements, constant = _parse(source, name, mentions)

    local_cache: dict[tuple[int, str, int], ast.expr | None] = {}

    def local_value(scope: ast.AST | None, wanted: str, before_line: int) -> ast.expr | None:
        if scope is None:
            return None
        key = (id(scope), wanted, before_line)
        if key in local_cache:
            return local_cache[key]
        candidates: list[ast.expr] = []
        stack = [scope]
        while stack:
            parent = stack.pop()
            for child in reversed(list(ast.iter_child_nodes(parent))):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    continue
                value = child.value if isinstance(child, (ast.Assign, ast.AnnAssign)) else None
                if (value is not None and child.lineno <= before_line
                        and isinstance(value, (ast.Constant, ast.JoinedStr))):
                    targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                    if any(isinstance(target, ast.Name) and target.id == wanted for target in targets):
                        candidates.append(value)
                stack.append(child)
        unique = {ast.dump(value) for value in candidates}
        result = candidates[0] if len(unique) == 1 else None
        local_cache[key] = result
        return result

    def text(node: ast.expr | None, scope: ast.AST | None, before_line: int) -> str:
        if node is None:
            return ""
        if isinstance(node, ast.Name):
            value = constant(node.id)
            if value is not None:
                return value
            value = local_value(scope, node.id, before_line)
            if isinstance(value, ast.Constant):
                return str(value.value)
            if value is not None:
                return ast.unparse(value)
        if isinstance(node, ast.Constant):
            return str(node.value)
        return ast.unparse(node)

    found: list[Site] = []
    # Walk only the statements that mention a skip, so the ratchet stays fast.
    marked = [source.count("\n", 0, at) + 1 for at in mentions]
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

    def visit(node: ast.AST, guard: str, scope: ast.AST | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = node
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
                    condition = text(node.args[0], scope, node.lineno) if node.args else ""
                    reason = node.args[1] if len(node.args) > 1 else None
                elif node.args:
                    reason = node.args[0]
                for keyword in node.keywords:
                    if keyword.arg in ("reason", "msg"):
                        reason = keyword.value
                why = text(reason, scope, node.lineno)
                found.append(Site(name, node.lineno + offset, call, condition, why,
                                  classify(call, condition, why)))
        if isinstance(node, ast.If):
            guard = ast.unparse(node.test)
        elif isinstance(node, ast.ExceptHandler):
            guard = f"except {ast.unparse(node.type) if node.type else ''}"
        for child in ast.iter_child_nodes(node):
            if relevant(child):
                visit(child, guard, scope)

    for offset, statement in statements:
        visit(statement, "", None)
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
