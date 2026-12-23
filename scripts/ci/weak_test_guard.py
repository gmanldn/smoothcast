"""Pure-AST guard for weak tests (#5833): nothing is imported or run.

``check_source`` returns plain-words findings for one test file. Rules:
no-assertion, tautology, broad-raises (and swallowed failures), unbounded-sleep,
skip-without-reason. Wiring into ship and the per-file baseline are separate steps.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import NamedTuple

CHECKING = ("assert", "raises", "warns", "fail", "expect", "verify", "check")
BROAD = {"Exception", "BaseException"}


class Finding(NamedTuple):
    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.message}"


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_mark(dec: ast.AST, mark: str) -> ast.Call | None:
    call = dec if isinstance(dec, ast.Call) else None
    target = call.func if call else dec
    return (call or ast.Call(func=target, args=[], keywords=[])) if _name(target) == mark else None


def _checks_something(fn: ast.AST) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, (ast.Assert, ast.Raise)):
            return True
        if isinstance(node, ast.Call) and any(word in _name(node.func).lower() for word in CHECKING):
            return True
        if isinstance(node, ast.withitem) and isinstance(node.context_expr, ast.Call) \
                and any(word in _name(node.context_expr.func).lower() for word in CHECKING):
            return True
    return _node_harness_checks(fn)


def _node_harness_checks(fn: ast.AST) -> bool:
    """Recognise assertions in a checked Node harness passed to subprocess.run.

    String literals are inspected without importing or executing the harness.
    Arbitrary subprocess text that merely contains an ``assert`` word is not a
    check. The assertion call must be part of Node input, and ``check=True``
    must propagate a failed process to pytest.
    """
    literals = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            if names:
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, TypeError, SyntaxError):
                    continue
                if isinstance(value, str):
                    literals.update({name: value for name in names})
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError):
                continue
            if isinstance(value, str):
                literals[node.target.id] = value

    for call in (node for node in ast.walk(fn) if isinstance(node, ast.Call)):
        target = call.func
        if (not isinstance(target, ast.Attribute) or target.attr != "run"
                or not isinstance(target.value, ast.Name) or target.value.id != "subprocess"):
            continue
        if (not call.args or not isinstance(call.args[0], (ast.List, ast.Tuple))
                or not call.args[0].elts):
            continue
        executable = call.args[0].elts[0]
        if not isinstance(executable, ast.Constant) or not isinstance(executable.value, str):
            continue
        if Path(executable.value).name.lower() not in {"node", "node.exe"}:
            continue
        keywords = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        if (not isinstance(keywords.get("check"), ast.Constant)
                or keywords["check"].value is not True or "input" not in keywords):
            continue
        input_expr = keywords["input"]
        names = {node.id for node in ast.walk(input_expr) if isinstance(node, ast.Name)}
        parts = [literals[name] for name in names if name in literals]
        parts.extend(node.value for node in ast.walk(input_expr)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str))
        harness = "\n".join(parts)
        module = re.search(r"\brequire\(\s*['\"](?:node:)?assert(?:/strict)?['\"]\s*\)", harness)
        imported_script = any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                              and node.func.id == "_script" for node in ast.walk(input_expr))
        builtin_check = re.search(
            r"\bassert\.(?:equal|deepEqual|strictEqual|notEqual|notDeepEqual|ok|match|throws|rejects)\s*\(",
            harness) and (module or imported_script)
        local_check = (re.search(r"\bconst\s+assert\s*=\s*\([^)]*\)\s*=>\s*\{[^}]*\bthrow\b",
                                 harness)
                       and re.search(r"\bassert\s*\(", harness))
        if builtin_check or local_check:
            return True
    return False


def _tautology(test: ast.expr) -> bool:
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left, right = test.left, test.comparators[0]
        if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
            return True
        return isinstance(test.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE)) and ast.dump(left) == ast.dump(right)
    return False


def _sleeps_outside_loops(fn: ast.AST):
    def walk(node, in_loop):
        for child in ast.iter_child_nodes(node):
            loop = in_loop or isinstance(child, (ast.While, ast.For, ast.AsyncFor))
            if isinstance(child, ast.Call) and _name(child.func) == "sleep" and not in_loop:
                yield child
            yield from walk(child, loop)
    yield from walk(fn, False)


def check_source(source: str, path: str = "<test>") -> list[Finding]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [Finding(path, exc.lineno or 1, "syntax", "file does not parse")]
    found: list[Finding] = []

    def add(node, rule, message):
        found.append(Finding(path, getattr(node, "lineno", 1), rule, message))

    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test"):
            if not _checks_something(fn):
                add(fn, "no-assertion", f"{fn.name} never asserts, raises or calls a checking helper")
            for node in ast.walk(fn):
                if isinstance(node, ast.Assert) and _tautology(node.test):
                    add(node, "tautology", "this assert can never fail")
                if isinstance(node, ast.ExceptHandler):
                    broad = node.type is None or _name(node.type) in BROAD
                    if broad and not any(isinstance(n, ast.Raise) for n in ast.walk(node)):
                        add(node, "swallowed-failure", "a broad except hides a failing test; catch the specific error or re-raise")
                if isinstance(node, ast.Call) and _name(node.func) in {"raises", "assertRaises"} \
                        and node.args and _name(node.args[0]) in BROAD:
                    add(node, "broad-raises", "raises(Exception) passes for any bug; name the expected error")
            for call in _sleeps_outside_loops(fn):
                add(call, "unbounded-sleep", "a fixed sleep is a timing guess; wait on a bounded condition instead")
        for dec in getattr(fn, "decorator_list", []):
            for mark in ("skip", "xfail"):
                call = _is_mark(dec, mark)
                if call and mark == "skip" and not call.args and not any(k.arg == "reason" for k in call.keywords):
                    add(dec, "skip-without-reason", "skip needs a reason string")
                if call and mark == "xfail" and not any(k.arg == "reason" for k in call.keywords):
                    add(dec, "skip-without-reason", "xfail needs a reason string")
    return sorted(found)


BASELINE = Path(__file__).resolve().parents[2] / "docs" / "weak-test-baseline.json"


def counts(findings: list[Finding]) -> dict[str, dict[str, int]]:
    """Findings per file and rule, the shape stored in the baseline."""
    out: dict[str, dict[str, int]] = {}
    for f in findings:
        per_file = out.setdefault(f.path, {})
        per_file[f.rule] = per_file.get(f.rule, 0) + 1
    return out


def over_baseline(findings: list[Finding], baseline: dict[str, dict[str, int]]) -> list[Finding]:
    """Findings in files whose count for a rule rose above that file's baseline."""
    now = counts(findings)
    risen = {(p, r) for p, rules in now.items() for r, n in rules.items() if n > baseline.get(p, {}).get(r, 0)}
    return [f for f in findings if (f.path, f.rule) in risen]


def scan(names: list[str]) -> list[Finding]:
    return [f for name in names for f in check_source(Path(name).read_text("utf-8"), name)]


def main(argv: list[str]) -> int:
    import json

    if argv[:1] == ["--write-baseline"]:
        BASELINE.write_text(json.dumps(counts(scan(argv[1:])), indent=1, sort_keys=True) + "\n", "utf-8")
        return 0
    findings = scan(argv)
    if BASELINE.exists():
        findings = over_baseline(findings, json.loads(BASELINE.read_text("utf-8")))
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
