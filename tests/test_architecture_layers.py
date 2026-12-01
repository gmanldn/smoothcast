"""Keep pure domain decision modules below toolkit and I/O layers (#690)."""
from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CORE_MODULES = frozenset({
    "ab_repeat",
    "action_state",
    "playback_state",
    "position_tracker",
    "progress_model",
    "state_labels",
    "stream_watchdog",
})
FORBIDDEN_IMPORTS = frozenset({"gi", "Gtk", "Adw", "socket", "subprocess"})


@lru_cache(maxsize=1)
def _imports() -> dict[str, set[str]]:
    paths = sorted((ROOT / "src").glob("*.py"))
    modules = {path.stem: path for path in paths}
    imports: dict[str, set[str]] = {}
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        targets: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets.add(node.module.split(".", 1)[0])
        imports[name] = targets
    return imports


def _transitive_imports(root: str, imports: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    pending = [root]
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        pending.extend(imported for imported in imports.get(module, ())
                       if imported in imports and imported not in seen)
    return seen


def test_pure_domain_import_closure_avoids_gui_process_and_socket_modules():
    imports = _imports()
    missing = CORE_MODULES - imports.keys()
    assert not missing, f"update the explicit core module set: {sorted(missing)}"

    violations = {}
    for module in sorted(CORE_MODULES):
        closure = _transitive_imports(module, imports)
        forbidden = sorted({name for dependency in closure
                            for name in imports[dependency] & FORBIDDEN_IMPORTS})
        if forbidden:
            violations[module] = forbidden
    assert not violations, (
        "core dependency closures must not import GTK, subprocess, or sockets: "
        f"{violations}"
    )
