"""No unguarded ``os.kill(pid, 0)`` liveness probe in shipped code (#4139).

On Windows CPython maps ``os.kill(pid, 0)`` to
``GenerateConsoleCtrlEvent(CTRL_C_EVENT)``, which Ctrl+C's every process on the
console: it killed the hosted Windows regression suite with KeyboardInterrupt.
Each probe must sit in a function that also branches on the platform.
"""
from __future__ import annotations

import ast
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARDS = {"name", "platform", "_IS_WINDOWS", "IS_WINDOWS", "is_windows"}
# Only spawned where /proc/self exists (Linux): never reached on Windows.
ALLOWED = {("scripts/headless_e2e.py", "_gone")}


def _signal_zero_or_ctrl(call: ast.Call) -> bool:
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "kill"
            and isinstance(func.value, ast.Name) and func.value.id == "os" and len(call.args) == 2):
        return False
    sig = call.args[1]
    if isinstance(sig, ast.Constant):
        return sig.value in (0, 1)
    return isinstance(sig, ast.Attribute) and sig.attr in ("CTRL_C_EVENT", "CTRL_BREAK_EVENT")


def _is_guard(n: ast.AST) -> bool:
    return ((isinstance(n, ast.Attribute) and n.attr in GUARDS)
            or (isinstance(n, ast.Name) and n.id in GUARDS)
            or (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in GUARDS))


def _probe_findings(tree: ast.AST, rel: str) -> list[str]:
    """One breadth-first walk; preserve the old recursive function-subtree semantics.

    A nested guard/probe belongs to every enclosing function, exactly as in the
    previous ast.walk(fn) scan. Breadth-first order preserves diagnostic order.
    """
    queue = deque([(tree, None)])
    parents = {}
    guarded = set()
    probes = {}
    while queue:
        node, fn = queue.popleft()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            parents[node] = fn
            fn = node
        if fn is not None:
            if _is_guard(node):
                owner = fn
                while owner is not None and owner not in guarded:
                    guarded.add(owner)
                    owner = parents[owner]
            if isinstance(node, ast.Call) and _signal_zero_or_ctrl(node):
                owner = fn
                while owner is not None:
                    probes.setdefault(owner, []).append(node.lineno)
                    owner = parents[owner]
        queue.extend((child, fn) for child in ast.iter_child_nodes(node))
    return [f"{rel}:{line} {fn.name}" for fn in parents
            if fn not in guarded and (rel, fn.name) not in ALLOWED
            for line in probes.get(fn, ())]


def _read_py(path: Path):
    # Cheap pre-filter: a file without ".kill(" cannot hold a probe, so skip the parse.
    text = path.read_text(encoding="utf-8")
    return ast.parse(text) if ".kill(" in text else None


def unguarded_probes(root: Path = ROOT) -> list[str]:
    bad = []
    for top in ("src", "scripts", "setup"):
        for path in sorted((root / top).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            tree = _read_py(path)
            if tree is None:
                continue
            bad.extend(_probe_findings(tree, rel))
    return bad


def test_every_signal_zero_probe_is_platform_guarded():
    assert unguarded_probes() == []


def test_the_guard_catches_the_bug_that_killed_the_windows_suite(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "leak.py").write_text(
        "import os\ndef pid_alive(pid):\n    os.kill(pid, 0)\n    return True\n", encoding="utf-8")
    assert unguarded_probes(tmp_path) == ["scripts/leak.py:3 pid_alive"]


def _old_findings(tree, rel):
    """Reference algorithm retained only as the independent traversal oracle."""
    bad = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or (rel, fn.name) in ALLOWED:
            continue
        probes = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and _signal_zero_or_ctrl(n)]
        if probes and not any(_is_guard(n) for n in ast.walk(fn)):
            bad.extend(f"{rel}:{n.lineno} {fn.name}" for n in probes)
    return bad


def test_single_walk_matches_previous_guard_for_nested_async_and_allowed_functions():
    tree = ast.parse('''
import os
os.kill(1, 0)
def outer(pid):
    os.kill(pid, 1)
    def inner():
        os.kill(pid, signal.CTRL_C_EVENT)
    if True:
        os.kill(pid, signal.CTRL_BREAK_EVENT)
async def guarded(pid):
    if os.name == "nt":
        return
    async def inner():
        os.kill(pid, 0)
def nested_guard(pid):
    os.kill(pid, 0)
    def guarded_inner():
        if IS_WINDOWS:
            return
        os.kill(pid, 1)
def _gone(pid):
    os.kill(pid, 0)
    def child():
        os.kill(pid, 1)
def ordinary(pid):
    os.kill(pid, 9)
''')
    for rel in ("scripts/headless_e2e.py", "src/other.py"):
        assert _probe_findings(tree, rel) == _old_findings(tree, rel)
    assert len(_probe_findings(tree, "scripts/headless_e2e.py")) == 6
    assert len(_probe_findings(tree, "src/other.py")) == 8


def test_single_walk_visits_each_node_once_even_with_nested_functions(monkeypatch):
    tree = ast.parse("\n".join("    " * i + f"def f{i}():" for i in range(60))
                     + "\n" + "    " * 60 + "os.kill(1, 0)\n")
    expected = len(list(ast.walk(tree)))
    original = ast.iter_child_nodes
    count = 0

    def counted(node):
        nonlocal count
        count += 1
        yield from original(node)

    monkeypatch.setattr(ast, "iter_child_nodes", counted)
    assert len(_probe_findings(tree, "src/nested.py")) == 60
    assert count == expected
