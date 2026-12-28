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
# ``getoutput``/``getstatusoutput`` wait for the child and take no timeout at all, so any call is a violation.
UNBOUNDED = {"getoutput", "getstatusoutput"}
# ``os.system`` and ``os.popen`` spawn a shell child and wait with no timeout parameter either.
OS_UNBOUNDED = {"system", "popen"}


def _has_timeout(node: ast.Call) -> bool:
    """``timeout=<value>`` or a ``**kwargs`` expansion; a literal ``timeout=None`` waits forever."""
    for k in node.keywords:
        if k.arg is None:
            return True
        if k.arg == "timeout":
            return not (isinstance(k.value, ast.Constant) and k.value.value is None)
    return False


def untimed_calls(source: str) -> list[tuple[int, str]]:
    """(line, name) of blocking subprocess calls lacking ``timeout=``."""
    tree = ast.parse(source)
    modules, bare, os_modules, os_bare = {"subprocess"}, set(), {"os"}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "subprocess"}
            os_modules |= {a.asname or a.name for a in node.names if a.name == "os"}
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            bare |= {a.asname or a.name for a in node.names if a.name in BLOCKING | UNBOUNDED}
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            os_bare |= {a.asname or a.name: a.name for a in node.names if a.name in OS_UNBOUNDED}
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in OS_UNBOUNDED \
                and isinstance(func.value, ast.Name) and func.value.id in os_modules:
            found.append((node.lineno, f"os.{func.attr}"))
            continue
        if isinstance(func, ast.Name) and func.id in os_bare:
            found.append((node.lineno, f"os.{os_bare[func.id]}"))
            continue
        if isinstance(func, ast.Attribute) and func.attr in BLOCKING | UNBOUNDED \
                and isinstance(func.value, ast.Name) and func.value.id in modules:
            name = func.attr
        elif isinstance(func, ast.Name) and func.id in bare:
            name = func.id
        else:
            continue
        if name in UNBOUNDED or not _has_timeout(node):
            found.append((node.lineno, name))
    return sorted(found)


def test_every_blocking_subprocess_call_in_src_has_a_timeout():
    offenders = [f"{p.relative_to(ROOT)}:{line} {name if name.startswith('os.') else 'subprocess.' + name}()"
                 for p in sorted((ROOT / "src").rglob("*.py"))
                 for line, name in untimed_calls(p.read_text(encoding="utf-8"))]
    assert not offenders, ("add timeout=<seconds> to blocking subprocess calls so a hung child "
                           "cannot block its caller forever: " + "; ".join(offenders))


def test_detector_flags_missing_timeout_and_accepts_the_safe_forms():
    bad = ("import subprocess\nimport subprocess as sp\nfrom subprocess import run as r\n"
           "subprocess.run(['a'])\nsp.check_output(['b'])\nr(['c'])\nsubprocess.call(['d'])\n")
    assert untimed_calls(bad) == [(4, "run"), (5, "check_output"), (6, "r"), (7, "call")]
    # A literal timeout=None waits forever, and getoutput has no timeout parameter to pass.
    evasive = ("import subprocess\nfrom subprocess import getstatusoutput\n"
               "subprocess.run(['a'], timeout=None)\nsubprocess.getoutput('b')\ngetstatusoutput('c')\n")
    assert untimed_calls(evasive) == [(3, "run"), (4, "getoutput"), (5, "getstatusoutput")]
    # os.system / os.popen wait for a shell child with no timeout parameter at all.
    shell = ("import os\nimport os as o\nfrom os import system as sh\n"
             "os.system('a')\no.popen('b')\nsh('c')\nos.getcwd()\n")
    assert untimed_calls(shell) == [(4, "os.system"), (5, "os.popen"), (6, "os.system")]
    good = ("import subprocess\nsubprocess.run(['a'], timeout=5)\nsubprocess.run(['a'], **kw)\n"
            "subprocess.Popen(['a'])\nother.run(['a'])\n")
    assert untimed_calls(good) == []
