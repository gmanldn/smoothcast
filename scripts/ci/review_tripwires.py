#!/usr/bin/env python3
"""Cheap source-bound review signals, not a semantic correctness verdict."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from pathlib import Path
import subprocess
import sys

from test_impact_gate import changed_paths, git

MAX_FILES = 100
MAX_BYTES = 2 * 1024 * 1024


def name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return name(node.value) + "." + node.attr
    return ""


def walk_scope(node):
    """Do not attribute nested function/class bodies to their parent."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield child
        yield from walk_scope(child)


def functions(tree, prefix=""):
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            yield prefix + node.name, node
            yield from functions(node, prefix + node.name + ".")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node


def success(node):
    if isinstance(node, ast.Constant):
        return node.value is True or type(node.value) is int and 200 <= node.value < 300
    if isinstance(node, ast.Tuple) and node.elts:
        return success(node.elts[0])
    if isinstance(node, ast.Dict):
        return any(isinstance(k, ast.Constant) and k.value in ("ok", "success")
                   and isinstance(v, ast.Constant) and v.value is True
                   for k, v in zip(node.keys, node.values))
    return False


def constant_success(node):
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    return len(body) == 1 and isinstance(body[0], ast.Return) and success(body[0].value)


def assertion(node):
    return (isinstance(node, ast.Assert) or isinstance(node, ast.Call)
            and (name(node.func) == "pytest.raises" or isinstance(node.func, ast.Attribute)
                 and node.func.attr.startswith("assert")))


def tautology(node):
    if isinstance(node, ast.Constant):
        return node.value is True
    return (isinstance(node, ast.Compare) and len(node.ops) == 1
            and isinstance(node.ops[0], ast.Eq)
            and ast.dump(node.left) == ast.dump(node.comparators[0])
            and isinstance(node.left, (ast.Name, ast.Constant)))


def disabled(node):
    if isinstance(node, ast.Name) and node.id.startswith("SKIP_UNLESS_"):  # a shared gate
        return True
    return name(node) in {"pytest.skip", "pytest.xfail", "self.skipTest", "pytest.mark.skip",
                          "pytest.mark.skipif", "pytest.mark.xfail", "unittest.skip",
                          "unittest.skipIf", "unittest.skipUnless", "unittest.expectedFailure"}


def parametrization(node):
    """Return source-stable parametrize decorators; dynamic case IDs stay unverified."""
    return tuple(ast.dump(decorator, include_attributes=False)
                 for decorator in node.decorator_list
                 if isinstance(decorator, ast.Call)
                 and name(decorator.func).endswith(".parametrize"))


def test_inventory(root, sha, paths):
    """Collect static pytest function/class scopes without importing candidate code."""
    paths = sorted(set(paths))
    if len(paths) > MAX_FILES:
        raise ValueError("too many test files for static node inventory")
    nodes, params = set(), {}
    for path in paths:
        if not path.startswith("tests/") or not path.endswith(".py"):
            raise ValueError(f"invalid test path in node inventory: {path}")
        tree = ast.parse(blob(root, sha, path))
        for item in tree.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                selector = f"{path}::{item.name}"
                nodes.add(selector)
                params[selector] = parametrization(item)
            elif isinstance(item, ast.ClassDef) and item.name.startswith("Test"):
                for method in item.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith("test_"):
                        selector = f"{path}::{item.name}::{method.name}"
                        nodes.add(selector)
                        params[selector] = parametrization(method)
    return nodes, params


def broad(node):
    return node is None or any(name(part) in {"Exception", "BaseException", "builtins.Exception", "builtins.BaseException"}
                               for part in ast.walk(node))


def signals(node, tests):
    found = Counter()
    for part in walk_scope(node):
        if tests:
            if isinstance(part, ast.Assert) and tautology(part.test):
                found["tautological-assertion"] += 1
            if disabled(part):
                found["test-disabled"] += 1
        elif isinstance(part, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            if any(isinstance(x, ast.Return) for stmt in part.finalbody
                   for x in (stmt, *walk_scope(stmt))
                   if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))):
                found["finally-return"] += 1
        elif isinstance(part, ast.ExceptHandler):
            if any(isinstance(x, ast.Return) and success(x.value) for x in walk_scope(part)):
                found["exception-success"] += 1
            if broad(part.type) and len(part.body) == 1 and isinstance(part.body[0], (ast.Pass, ast.Continue)):
                found["broad-silence"] += 1
    return found


def compare(path, before, after):
    old, new = ast.parse(before), ast.parse(after)
    old_nodes, new_nodes = list(functions(old)), list(functions(new))
    old_funcs, new_funcs = dict(old_nodes), dict(new_nodes)
    tests = path.startswith("tests/")
    findings = set()
    if tests:
        old_counts = Counter(scope for scope, _ in old_nodes)
        new_counts = Counter(scope for scope, _ in new_nodes)
        for scope, count in new_counts.items():
            if count > max(1, old_counts[scope]):
                findings.add(("test-scope-shadowed", scope))
    for scope, node in old_funcs.items():
        current = new_funcs.get(scope)
        if tests and scope.rsplit(".", 1)[-1].startswith("test_"):
            if current is None:
                findings.add(("test-removed", scope))
            else:
                if sum(map(assertion, walk_scope(current))) < sum(map(assertion, walk_scope(node))):
                    findings.add(("assertion-count-reduced", scope))
                if parametrization(current) != parametrization(node):
                    findings.add(("test-parameterization-changed", scope))
        elif (not tests and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
              and isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef))
              and constant_success(current) and not constant_success(node)):
            findings.add(("constant-success-replacement", scope))
    for scope, node in [("<module>", new), *new_funcs.items()]:
        previous = old if scope == "<module>" else old_funcs.get(scope)
        prior = signals(previous, tests) if previous is not None else Counter()
        for kind in signals(node, tests) - prior:
            findings.add((kind, scope))
    return sorted(findings)


def blob(root, sha, path):
    ref = sha + ":" + path
    size = int(git(root, "cat-file", "-s", ref))
    if size > MAX_BYTES:
        raise ValueError(f"review size limit exceeded: {path}")
    return git(root, "show", ref).decode("utf-8")


def audit(root, base, head):
    changes = {p: status for p, status in changed_paths(root, base, head).items()
               if p.endswith(".py")}
    if len(changes) > MAX_FILES:
        raise ValueError("too many changed Python files for one audit slice")
    findings = []
    for path, status in sorted(changes.items()):
        if status not in {"A", "M", "D"}:
            raise ValueError(f"unsupported change status for {path}: {status}")
        before = "" if status == "A" else blob(root, base, path)
        after = "" if status == "D" else blob(root, head, path)
        findings.extend((path, kind, scope) for kind, scope in compare(path, before, after))
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--strict", action="store_true", help="nonzero on review findings")
    args = parser.parse_args(argv)
    try:
        findings = audit(args.root, args.base, args.head)
    except (ValueError, OSError, SyntaxError, subprocess.SubprocessError) as exc:
        print(f"INCOMPLETE review audit: {exc}", file=sys.stderr)
        return 2
    for path, kind, scope in findings:
        print(f"REVIEW {path}::{scope}: {kind}")
    print(f"Review signals: {len(findings)}; absence is not proof of correctness.")
    return int(args.strict and bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
