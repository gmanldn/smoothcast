"""No unguarded ``os.kill(pid, 0)`` liveness probe in shipped code (#4139).

On Windows CPython maps ``os.kill(pid, 0)`` to
``GenerateConsoleCtrlEvent(CTRL_C_EVENT)``, which Ctrl+C's every process on the
console: it killed the hosted Windows regression suite with KeyboardInterrupt.
Each probe must sit in a function that also branches on the platform.
"""
from __future__ import annotations

import ast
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


def _guarded(fn: ast.AST) -> bool:
    return any((isinstance(n, ast.Attribute) and n.attr in GUARDS)
               or (isinstance(n, ast.Name) and n.id in GUARDS)
               or (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in GUARDS)
               for n in ast.walk(fn))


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
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or (rel, fn.name) in ALLOWED:
                    continue
                probes = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and _signal_zero_or_ctrl(n)]
                if probes and not _guarded(fn):
                    bad.extend(f"{rel}:{n.lineno} {fn.name}" for n in probes)
    return bad


def test_every_signal_zero_probe_is_platform_guarded():
    assert unguarded_probes() == []


def test_the_guard_catches_the_bug_that_killed_the_windows_suite(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "leak.py").write_text(
        "import os\ndef pid_alive(pid):\n    os.kill(pid, 0)\n    return True\n", encoding="utf-8")
    assert unguarded_probes(tmp_path) == ["scripts/leak.py:3 pid_alive"]
