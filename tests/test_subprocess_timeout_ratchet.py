"""Ratchet: every blocking ``subprocess`` call in ``src`` carries a ``timeout``.

A child that never exits (hung ffmpeg, catt, powershell) otherwise blocks its
caller forever, which on a worker thread silently starves the pool and on the
GUI thread freezes the window. ``subprocess.run``, ``check_output``,
``check_call`` and ``call`` wait for the child, so each must pass ``timeout=``.
A ``**kwargs`` expansion is trusted (the callee owns the timeout). Long-lived
children use ``Popen`` and are outside this rule. No allowlist: the tree is clean.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCKING = {"run", "check_output", "check_call", "call"}


def untimed_calls(source: str) -> list[tuple[int, str]]:
    """(line, name) of blocking subprocess calls lacking ``timeout=``."""
    tree = ast.parse(source)
    modules, bare = {"subprocess"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "subprocess"}
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            bare |= {a.asname or a.name for a in node.names if a.name in BLOCKING}
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in BLOCKING \
                and isinstance(func.value, ast.Name) and func.value.id in modules:
            name = func.attr
        elif isinstance(func, ast.Name) and func.id in bare:
            name = func.id
        else:
            continue
        if not any(k.arg in (None, "timeout") for k in node.keywords):
            found.append((node.lineno, name))
    return sorted(found)


def test_every_blocking_subprocess_call_in_src_has_a_timeout():
    offenders = [f"{p.relative_to(ROOT)}:{line} subprocess.{name}()"
                 for p in sorted((ROOT / "src").rglob("*.py"))
                 for line, name in untimed_calls(p.read_text(encoding="utf-8"))]
    assert not offenders, ("add timeout=<seconds> to blocking subprocess calls so a hung child "
                           "cannot block its caller forever: " + "; ".join(offenders))


def test_detector_flags_missing_timeout_and_accepts_the_safe_forms():
    bad = ("import subprocess\nimport subprocess as sp\nfrom subprocess import run as r\n"
           "subprocess.run(['a'])\nsp.check_output(['b'])\nr(['c'])\nsubprocess.call(['d'])\n")
    assert untimed_calls(bad) == [(4, "run"), (5, "check_output"), (6, "r"), (7, "call")]
    good = ("import subprocess\nsubprocess.run(['a'], timeout=5)\nsubprocess.run(['a'], **kw)\n"
            "subprocess.Popen(['a'])\nother.run(['a'])\n")
    assert untimed_calls(good) == []
