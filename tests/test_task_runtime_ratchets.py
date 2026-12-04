"""Ratchets for #696: every task has an owner scope and a cancel path; no idle_add storms."""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
_RUNTIME_NAMES = {"rt", "runtime", "_runtime", "_lifecycle_runtime", "shared()", "task_runtime"}


def _runtime_calls():
    """Yield (file, line, method, scope_arg) for runtime submit/spawn_daemon calls."""
    for path in sorted(SRC.glob("*.py")):
        if path.name == "task_runtime.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            method = node.func.attr
            if method not in ("submit", "spawn_daemon"):
                continue
            text = ast.unparse(node.func.value)
            if not any(text.endswith(n) for n in _RUNTIME_NAMES):
                continue
            index = 1
            scope = node.args[index] if len(node.args) > index else None
            yield path.name, node.lineno, method, scope


def test_runtime_call_sites_are_discovered():
    assert sum(1 for _ in _runtime_calls()) >= 40


def test_every_runtime_task_names_an_owner_scope():
    bad = []
    for name, line, method, scope in _runtime_calls():
        if scope is None or (isinstance(scope, ast.Constant) and scope.value is None):
            bad.append(f"{name}:{line} {method}")
    assert not bad, f"pass a Scope (cancel path) to every task: {bad}"


# Raw GLib.idle_add call sites per file. Hot paths use ui_dispatcher.CoalescingDispatcher,
# owner_loop, or a source-id guard; new raw idle_add calls need a justification here.
IDLE_ADD_ALLOWED = {
    "cast_control.py": 6,  # startup/one-shot lifecycle hops
    "find_ui.py": 1,  # batched rendering; single tracked source id
    "music_import_ui.py": 2,  # progress already throttled (PROGRESS_INTERVAL, every 16 tags)
    "preferences_update_ui.py": 4,  # one-shot completion of a user-started check
    "preferences_link_ui.py": 1,  # one-shot setup completion
}


def test_raw_idle_add_does_not_grow():
    found = {p.name: p.read_text(encoding="utf-8").count("GLib.idle_add(") for p in sorted(SRC.glob("*.py"))}
    found = {n: c for n, c in found.items() if c}
    worse = {n: (c, IDLE_ADD_ALLOWED.get(n, 0)) for n, c in found.items() if c > IDLE_ADD_ALLOWED.get(n, 0)}
    assert not worse, f"route UI hops through CoalescingDispatcher (found, allowed): {worse}"
    fixed = {n: a for n, a in IDLE_ADD_ALLOWED.items() if found.get(n, 0) < a}
    assert not fixed, f"lower these entries: {fixed}"


def test_music_import_progress_is_throttled(tmp_path):
    import sys
    sys.path.insert(0, str(SRC))
    import music_import

    total = music_import.PROGRESS_INTERVAL * 4
    for n in range(total):
        (tmp_path / f"{n}.mp3").write_bytes(b"")
    calls = []
    result = music_import.discover([tmp_path], progress=calls.append)
    assert result.visited >= total
    assert 0 < len(calls) <= result.visited // music_import.PROGRESS_INTERVAL + 2
