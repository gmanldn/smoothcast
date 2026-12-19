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


class _LazyImports(dict):
    """Module -> imported top-level names, parsing a source file only when first asked.

    The closure walk reaches a small part of ``src``; parsing every module up
    front cost seconds for no extra coverage.
    """

    def __init__(self) -> None:
        super().__init__()
        self._paths = {path.stem: path for path in sorted((ROOT / "src").glob("*.py"))}

    def __contains__(self, name: object) -> bool:
        return name in self._paths

    def keys(self):  # type: ignore[override]
        return self._paths.keys()

    def __missing__(self, name: str) -> set[str]:
        tree = ast.parse(self._paths[name].read_text(encoding="utf-8"),
                         filename=str(self._paths[name]))
        targets: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets.add(node.module.split(".", 1)[0])
        self[name] = targets
        return targets

    def get(self, name, default=None):  # type: ignore[override]
        return self[name] if name in self._paths else default


@lru_cache(maxsize=1)
def _imports() -> dict[str, set[str]]:
    return _LazyImports()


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
