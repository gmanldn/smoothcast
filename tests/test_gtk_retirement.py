"""GTK retirement ratchet (#2007): the GTK-dependent set may only shrink.

Owner decision (1-2 Dec 2026): SmoothCast becomes a supervised media service
with one web UI, and mandatory GTK is removed after headless parity. This test
makes that migration measurable:

* ``GTK_DEPENDENT`` lists every ``src`` module that needs ``gi`` at import
  time, directly or through another ``src`` module. A new module may not join
  it (GTK-only features are frozen), and a module that no longer needs GTK
  must be deleted from it, so the list only ever shrinks.
* ``GTK_RUNTIME`` lists every ``src`` module that uses GTK at all: a ``gi``
  import anywhere (module level or inside a function) or a ``gi_lazy``
  namespace. Leaving ``GTK_DEPENDENT`` through ``gi_lazy`` or a lazy import
  makes a module importable without PyGObject; it does not stop it calling
  GTK. This list is the honest measure, and also only shrinks.
* GTK is removable only when both lists are empty (``gi_lazy`` then has no
  users and is deleted with them).
* ``SERVICE_CORE`` names the modules a headless service runs on (portal,
  queue, streaming, mesh, updates). They must stay importable with ``gi``
  blocked; a runtime check confirms the static model for them.

Only import-time imports count: module and class bodies, including ``if``/
``try``/``with`` blocks, but not function bodies or ``if TYPE_CHECKING:``.
Lazy imports inside functions are how a module defers GTK to the desktop path.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys

SRC = Path(__file__).resolve().parents[1] / "src"

# Shrink-only. Remove a name when its module stops needing GTK at import time.
GTK_DEPENDENT = frozenset({
    "cast_control", "cast_widgets", "preferences_ui",
})

# Shrink-only. Every module that still calls GTK at some point (see docstring).
GTK_RUNTIME = GTK_DEPENDENT | frozenset({
    "bookmark_ui", "cast_app_lifecycle", "cast_av", "cast_ui", "cast_discovery", "cast_lifecycle_actions",
    "cast_portal", "cast_portal_host", "cast_portal_room", "cast_queue", "cast_remote_url",
    "cast_settings", "cli", "error_banner_ui", "find_ui", "gui_link_add",
    "idle_chrome", "interaction_benchmark", "jank_ui", "library_folders_ui", "mesh_heartbeat_ui",
    "mesh_ui", "mpris", "music_import_ui", "network_activity_ui", "panel_ui", "peer_discovery_ui",
    "picture_check", "playlist_ui",
    "preferences_diagnose_ui", "preferences_link_ui", "preferences_picture_ui",
    "preferences_room_ui", "preferences_tracks_ui", "preferences_update_ui", "queue_row_ui", "queue_selection",
    "selftest_hold", "text_fit", "update_button",
})

# Grow-only. The headless service path; none of these may need GTK.
SERVICE_CORE = (
    "async_jobs", "cast_host", "cast_mesh", "cast_portal_queue", "castctl", "control_api", "dlna", "dlna_receiver_port",
    "library_index", "lifecycle_core", "link_acquisition", "local_api", "local_playback", "media_catalogue",
    "mesh_service", "mpris_service", "playback_state", "portal", "portal_cast_upload", "portal_commands", "portal_dispatch",
    "portal_host_core", "portal_host_ops", "portal_library_attach", "portal_room_core", "portal_status_view", "portal_update_runner", "portal_uploads", "queue_core", "receiver_ports", "room_service", "sc_core", "server", "session_plan", "settings", "store", "streamer",
    "ui_async", "update_installed",
)


def _is_type_checking(test: ast.expr) -> bool:
    return "TYPE_CHECKING" in ast.unparse(test)


def _import_time_imports(path: Path) -> set[str]:
    found: set[str] = set()

    def visit(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, ast.Import):
                found.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
            elif isinstance(node, ast.If) and _is_type_checking(node.test):
                visit(node.orelse)
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                visit(node.body)
                visit(getattr(node, "orelse", []))
                for handler in getattr(node, "handlers", []):
                    visit(handler.body)
                visit(getattr(node, "finalbody", []))
            elif isinstance(node, ast.ClassDef):
                visit(node.body)

    visit(ast.parse(path.read_text(encoding="utf-8")).body)
    return found


def gtk_dependent() -> set[str]:
    """Every src module that imports gi at import time, directly or transitively."""
    modules = {path.stem: path for path in SRC.glob("*.py")}
    graph = {name: _import_time_imports(path) & (set(modules) | {"gi"})
             for name, path in modules.items()}
    needs = {name for name, imported in graph.items() if "gi" in imported}
    changed = True
    while changed:  # fixed point over the import graph, cycles included
        changed = False
        for name, imported in graph.items():
            if name not in needs and imported & needs:
                needs.add(name)
                changed = True
    return needs


def test_no_new_module_depends_on_gtk():
    added = sorted(gtk_dependent() - GTK_DEPENDENT)
    assert not added, (
        f"new import-time GTK dependency: {added}. GTK-only work is frozen (#2007): "
        "put the logic in a GTK-free module, or import gi lazily inside the desktop-only function.")


def test_gtk_dependent_list_only_shrinks():
    stale = sorted(GTK_DEPENDENT - gtk_dependent())
    assert not stale, (
        f"{stale} no longer need GTK at import time: delete them from GTK_DEPENDENT "
        "so the ratchet keeps the progress (#2007).")


def test_service_core_never_needs_gtk_statically():
    assert not set(SERVICE_CORE) & GTK_DEPENDENT
    assert not set(SERVICE_CORE) & gtk_dependent()
    assert all((SRC / f"{name}.py").is_file() for name in SERVICE_CORE)


# Desktop controllers whose logic now imports without GTK, so their tests can run on
# GitHub-hosted runners that have no PyGObject (#961). Their dialog and widget calls
# go through gi_lazy, which loads GTK only on first use. Grow-only.
GI_FREE_CONTROLLERS = ("cast_av", "cast_discovery", "cast_portal", "cast_lifecycle", "cast_lifecycle_actions",
                       "cast_portal_host", "cast_queue", "cast_remote_url", "cast_session",
                       "cast_ui", "cast_ui_timers", "find_ui", "gi_lazy", "panel_ui", "queue_selection")


def _import_with_gi_blocked(names) -> subprocess.CompletedProcess:
    code = (
        "import importlib, importlib.abc, sys\n"
        "class Block(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name == 'gi' or name.startswith('gi.'):\n"
        "            raise ImportError('gi is blocked: the service path must not need GTK')\n"
        "sys.meta_path.insert(0, Block())\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        f"for name in {tuple(names)!r}:\n"
        "    importlib.import_module(name)\n"
    )
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["SMOOTHCAST_TEST_CONTEXT"] = "1"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          timeout=120, env=env, cwd=SRC.parent)


def test_service_core_imports_with_gi_blocked():
    # Confirms the static model for the service path, including dynamic imports.
    result = _import_with_gi_blocked(SERVICE_CORE)
    assert result.returncode == 0, result.stderr[-2000:]


def test_gi_free_controllers_import_with_gi_blocked():
    assert not set(GI_FREE_CONTROLLERS) & GTK_DEPENDENT
    result = _import_with_gi_blocked(GI_FREE_CONTROLLERS)
    assert result.returncode == 0, result.stderr[-2000:]



def test_every_gi_lazy_module_outside_gtk_dependent_really_imports_without_gtk():
    """The static model cannot see a gi_lazy name used at import time (a widget base class,
    a decorator, a default argument); only a real import with gi blocked proves it (#961)."""
    lazy = sorted(path.stem for path in SRC.glob("*.py")
                  if path.stem != "gi_lazy" and path.stem not in GTK_DEPENDENT
                  and "from gi_lazy import" in path.read_text(encoding="utf-8"))
    assert lazy
    result = _import_with_gi_blocked(lazy)
    assert result.returncode == 0, (
        "a module left GTK_DEPENDENT through gi_lazy but still needs GTK to import; "
        "keep it in GTK_DEPENDENT:\n" + result.stderr[-2000:])

def test_queue_checkpoint_path_matches_the_desktop_owner():
    import pytest

    pytest.importorskip("gi")
    sys.path.insert(0, str(SRC))
    import cast_queue
    import cast_widgets

    assert cast_queue.ROOM_CHECKPOINT_FILE == cast_widgets.ROOM_CHECKPOINT_FILE


def test_ui_async_runs_on_an_injected_owner_without_gtk(monkeypatch):
    sys.path.insert(0, str(SRC))
    import ui_async

    monkeypatch.setattr(ui_async, "_dispatcher", None)
    monkeypatch.setattr(ui_async.Async, "_domains", None)
    try:
        ui_async.Async.run(lambda: 1)
    except RuntimeError as exc:
        assert "not configured" in str(exc)
    else:
        raise AssertionError("unconfigured ui_async must refuse work")


def test_gi_lazy_defers_gtk_until_first_use():
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import gi_lazy\n"
        "assert 'gi' not in sys.modules, 'importing gi_lazy must not load gi'\n"
        "print(repr(gi_lazy.GLib))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            timeout=60, cwd=SRC.parent)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "<gi_lazy GLib>"


def test_gi_lazy_resolves_the_real_namespace():
    import pytest

    pytest.importorskip("gi")
    sys.path.insert(0, str(SRC))
    import gi_lazy
    from gi.repository import GLib

    assert gi_lazy.GLib.idle_add is GLib.idle_add
    assert gi_lazy.Gtk.INVALID_LIST_POSITION == 0xFFFFFFFF


def test_gi_lazy_patches_reach_the_real_namespace(monkeypatch):
    import pytest

    pytest.importorskip("gi")
    sys.path.insert(0, str(SRC))
    import gi_lazy
    from gi.repository import GLib

    marker = object()
    monkeypatch.setattr(gi_lazy.GLib, "timeout_add", marker)
    assert GLib.timeout_add is marker and gi_lazy.GLib.timeout_add is marker
    monkeypatch.undo()
    assert GLib.timeout_add is not marker


def _touches_gtk(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import) and any(
                alias.name == "gi" or alias.name.startswith("gi.") for alias in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and (
                node.module in ("gi", "gi_lazy") or node.module.startswith("gi.")):
            return True
    return False


def gtk_runtime() -> set[str]:
    """Every src module that uses GTK at any time, not only at import (gi_lazy excluded)."""
    return {path.stem for path in SRC.glob("*.py")
            if path.stem != "gi_lazy" and _touches_gtk(path)} | gtk_dependent()


def test_no_new_module_calls_gtk_at_runtime():
    added = sorted(gtk_runtime() - GTK_RUNTIME)
    assert not added, (
        f"new GTK use: {added}. GTK-only work is frozen (#2007); deferring the import "
        "through gi_lazy still counts, because the module still calls GTK.")


def test_gtk_runtime_list_only_shrinks():
    stale = sorted(GTK_RUNTIME - gtk_runtime())
    assert not stale, (
        f"{stale} no longer use GTK at all: delete them from GTK_RUNTIME (#2007).")


def test_runtime_list_contains_the_import_time_list():
    assert GTK_DEPENDENT <= GTK_RUNTIME
