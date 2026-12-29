"""Source/AST access for tests that assert on the GUI module set.

``cast_control.py`` was split into ``cast_widgets.py`` (shared constants, config
helpers, custom widgets) plus one mixin module per concern (``cast_ui``,
``cast_queue``, ``cast_session``, ``cast_av``, ``cast_lifecycle`` and focused
UI mixins). ``MainWindow``
now inherits those mixins, so the GUI source a test cares about is spread across
files.

This helper keeps the existing source-text and AST assertions working without
each test knowing the module layout:

* :func:`combined_source` - every GUI module concatenated, for substring checks.
* :func:`main_window_source` - a synthetic ``class MainWindow`` reassembling
  ``MainWindow`` plus every mixin method, so AST lookups still find them.
* :func:`main_window_methods` - ``{method name: source}`` for that synthetic class.

Pure text/AST only: never imports GTK or starts a window.
"""
from __future__ import annotations

import ast
import atexit
import inspect
import os
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Order matters only for readability; combined_source() joins them in this order.
GUI_MODULES = (
    "cast_widgets.py",
    "bookmark_ui.py",
    "cast_ui.py",
    "panel_ui.py",
    "cast_settings.py",
    "preferences_ui.py",
    "preferences_room_ui.py",
    "library_folders_ui.py",
    "cast_queue.py",
    "queue_preview.py",
    "queue_selection.py",
    "watch_recorder.py",
    "queue_visibility.py",
    "cast_discovery.py",
    "queue_row_ui.py",
    "playlist_ui.py",
    "cast_ab_repeat_ui.py",
    "cast_session.py",
    "cast_path.py",
    "cast_session_controls.py",
    "cast_remote_url.py",
    "remote_url_handoff.py",
    "cast_retry_ui.py",
    "cast_av.py",
    "cast_subtitle_files.py",
    "cast_lifecycle_actions.py",
    "cast_lifecycle.py",
    "cast_ui_timers.py",
    "find_ui.py",
    "room_checkpoint_ui.py",
    "cast_portal_queue.py",
    "cast_portal_host.py",
    "portal_upload_recovery.py",
    "cast_portal_room.py",
    "cast_portal.py",
    "portal_dispatch.py",
    "cast_subtitles.py",
    "cast_audio_sync.py",
    "cast_control.py",
)

# Mixin classes that contribute MainWindow methods.
MIXIN_CLASSES = ("UiMixin", "PanelMixin", "BookmarkUiMixin", "SettingsCardMixin", "SettingsCardController", "PortalHostController", "PortalController", "UiTimerController", "PortalQueueController", "LifecycleController", "AvController", "QueueController", "QueuePreviewController", "QueueSelectionController", "WatchRecorder", "PlaylistController", "QueueRowController", "QueuePrewarmController", "MusicImportController", "DeviceDiscoveryController", "LifecycleActionsController", "QueueMixin", "QueueRowMixin", "PlaylistMixin", "AbRepeatUiMixin", "CastPathMixin", "SessionMixin", "SessionControlsMixin", "AvMixin", "SubtitleFileMixin", "LifecycleMixin", "LifecycleActionsMixin", "UiTimerMixin", "FindMixin", "RoomCheckpointUiMixin", "PortalUploadRecoveryMixin", "PortalMixin", "PortalRoomMixin", "PortalHostMixin", "PortalQueueMixin", "SubtitleMixin", "AudioSyncMixin", "RetryMixin", "DeviceDiscoveryMixin", "RemoteUrlCastMixin", "RemoteUrlHandoffMixin")


# GUI_MODULES the retirement manifest (docs/GTK_DELETION_MANIFEST.md, A1/A2) deletes or
# moves out: every entry not classed ENGINE.  The ENGINE modules are GTK-free and survive.
SURVIVING_GUI_MODULES = frozenset({
    "cast_session.py", "cast_path.py", "cast_session_controls.py", "cast_lifecycle.py",
    "cast_subtitle_files.py", "cast_subtitles.py", "cast_audio_sync.py", "cast_ui_timers.py",
    "queue_visibility.py", "room_checkpoint_ui.py", "portal_upload_recovery.py",
    "cast_portal_queue.py", "portal_dispatch.py", "remote_url_handoff.py",
})
DOOMED_GUI_MODULES = frozenset(GUI_MODULES) - SURVIVING_GUI_MODULES
# Native modules (manifest A1) that tests read directly rather than through GUI_MODULES.
OTHER_NATIVE_MODULES = frozenset(['cast_app_lifecycle.py', 'error_banner_ui.py', 'gui_link_add.py', 'idle_chrome.py', 'interaction_benchmark.py', 'jank_ui.py', 'mesh_heartbeat_ui.py', 'mesh_ui.py', 'mpris.py', 'music_import_ui.py', 'network_activity_ui.py', 'peer_discovery_ui.py', 'picture_check.py', 'preferences_diagnose_ui.py', 'preferences_link_ui.py', 'preferences_picture_ui.py', 'preferences_tracks_ui.py', 'preferences_update_ui.py', 'selftest_hold.py', 'text_fit.py', 'update_button.py'])
NATIVE_MODULES = frozenset(GUI_MODULES) | OTHER_NATIVE_MODULES

# Simulate the deletion without touching a file: ``SMOOTHCAST_GUI_ABSENT=doomed`` hides every
# DOOMED_GUI_MODULES entry, a comma list hides just those names.  Real missing files count too.
ABSENT_ENV = "SMOOTHCAST_GUI_ABSENT"
# Still on disk under a native name but no longer the native module: since the cutover
# (#2007) src/cast_control.py is a GTK-free bridge for pre-cutover launchers and updaters,
# so its native window source is gone and readers of it must skip like any deleted module.
BRIDGES = frozenset({"cast_control.py"})
# requires_gui_modules(ANY_DOOMED): the assertions scan combined source text; skip if any doomed module is gone.
ANY_DOOMED = "doomed"


def absent_modules() -> frozenset[str]:
    """GUI modules a test must treat as gone: simulated through the env var, or missing on disk."""
    raw = os.environ.get(ABSENT_ENV, "").strip()
    simulated = (DOOMED_GUI_MODULES | OTHER_NATIVE_MODULES if raw == "doomed"
                 else frozenset(n.strip() for n in raw.split(",") if n.strip()))
    unknown = simulated - NATIVE_MODULES
    if unknown:
        raise ValueError(f"{ABSENT_ENV} names modules outside the native set: {sorted(unknown)}")
    return simulated | BRIDGES | {name for name in NATIVE_MODULES if not (ROOT / "src" / name).exists()}


def requires_gui_modules(*names: str):
    """Greppable tolerance mark: SKIP (never silently pass) once a named GUI module is gone.

    Use as ``pytestmark = requires_gui_modules("cast_ui.py", ...)`` or as a decorator.  While every
    named module exists the test asserts in full.  No names declares the test reads only
    surviving ENGINE modules and needs no tolerance (checked under simulated deletion).
    """
    import pytest
    unknown = [name for name in names if name not in NATIVE_MODULES and name != ANY_DOOMED]
    if unknown:
        raise ValueError(f"requires_gui_modules names modules outside the native set: {unknown}")
    wanted = set(names)
    if ANY_DOOMED in wanted:  # source text spread across the native modules: any loss may break it
        wanted = (wanted - {ANY_DOOMED}) | DOOMED_GUI_MODULES
    gone = sorted(wanted & absent_modules())
    reason = (f"native GUI source {', '.join(gone)} no longer exists (GTK retired); this test guards "
              "native-window source text only (gui_source.requires_gui_modules)")
    return pytest.mark.skipif(bool(gone), reason=reason)


def read_native_source(name: str) -> str:
    """Source text of a native module a test reads directly, or "" once it is gone.

    Pair it with ``requires_gui_modules(name)`` so the emptiness never reaches an assertion.
    """
    path = ROOT / "src" / name
    return "" if name in absent_modules() or not path.exists() else path.read_text(encoding="utf-8")


def gui_paths() -> tuple[Path, ...]:
    gone = absent_modules()
    return tuple(ROOT / "src" / name for name in GUI_MODULES if name not in gone)


def reset_caches() -> None:
    """Drop every cached snapshot (the env var or file set changed)."""
    for fn in (_module_sources, _cached_main_window_method_nodes, _cached_main_window_source,
               _cached_main_window_methods):
        fn.cache_clear()


def module_sources() -> list[str]:
    return list(_module_sources())


@lru_cache(maxsize=1)
def _module_sources() -> tuple[str, ...]:
    """Read the fixed GUI source snapshot once per pytest process."""
    return tuple(path.read_text(encoding="utf-8") for path in gui_paths())


def combined_source() -> str:
    """All GUI module source concatenated (valid Python when parsed)."""
    return "\n\n\n".join(module_sources())


def _main_window_method_nodes():
    yield from _cached_main_window_method_nodes()


@lru_cache(maxsize=1)
def _cached_main_window_method_nodes():
    """Yield (source, node, segment) for MainWindow and every mixin method.

    ``segment`` keeps the original indentation, unlike ``ast.get_source_segment``
    which strips the first line's leading whitespace.
    """
    methods = []
    for path, source in zip(gui_paths(), _module_sources()):
        tree = ast.parse(source, filename=str(path))
        lines = source.splitlines(keepends=True)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if node.name != "MainWindow" and node.name not in MIXIN_CLASSES:
                continue
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    segment = "".join(lines[method.lineno - 1:method.end_lineno])
                    # Controller methods read ``w = self.w``; exec'd test hosts have no ``.w``.
                    segment = segment.replace("        w = self.w\n", '        w = getattr(self, "w", self)\n')
                    methods.append((source, method, segment))
    return tuple(methods)


def main_window_source() -> str:
    """Synthetic ``class MainWindow`` holding every GUI method body."""
    return _cached_main_window_source()


@lru_cache(maxsize=1)
def _cached_main_window_source() -> str:
    parts = ["class MainWindow:"]
    for _source, _node, segment in _main_window_method_nodes():
        parts.append(segment.rstrip("\n"))
    return "\n".join(parts) + "\n"


def main_window_tree() -> ast.Module:
    return ast.parse(main_window_source())


def legacy_self(source: str) -> str:
    """Rewrite controller ``w``-style source back to ``self`` for text assertions."""
    import re
    source = source.replace('        w = getattr(self, "w", self)\n', "").replace("        w = self.w\n", "")
    return re.sub(r"(?<![\w.])w\.", "self.", source)


def main_window_methods_legacy() -> dict[str, str]:
    return {k: legacy_self(v) for k, v in main_window_methods().items()}


def main_window_methods() -> dict[str, str]:
    """``{method name: exact source segment}`` for the reassembled MainWindow."""
    return dict(_cached_main_window_methods())


@lru_cache(maxsize=1)
def _cached_main_window_methods() -> dict[str, str]:
    source = main_window_source()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "MainWindow":
            return {
                method.name: ast.get_source_segment(source, method)
                for method in node.body
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    return {}


def cast_path_helpers() -> dict:
    """The real module-level functions of cast_path, so a slice gets a new one by itself (#10296)."""
    import cast_path
    return {name: value for name, value in vars(cast_path).items()
            if inspect.isfunction(value) and value.__module__ == cast_path.__name__}


def unsupplied_cast_path_names(function) -> list[str]:
    """Names a function lifted from cast_path.py reads, that file defines and its namespace lacks."""
    tree = ast.parse((ROOT / "src" / "cast_path.py").read_text(encoding="utf-8"))
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    defined |= {target.id for node in tree.body if isinstance(node, ast.Assign)
                for target in node.targets if isinstance(target, ast.Name)}
    codes, read = [function.__code__], set()
    while codes:
        code = codes.pop()
        read.update(code.co_names)
        codes.extend(const for const in code.co_consts if inspect.iscode(const))
    return sorted((read & defined) - function.__globals__.keys())


def handler_globals() -> dict:
    """Globals every ``exec``-ed GUI handler needs, with a throwaway CONFIG_DIR.

    Handlers lifted out of the mixins run in a hand-built namespace, so each
    module the production code imports must be supplied. Keeping those that
    are not specific to one test here means a new production import is one edit
    in one place. ``CONFIG_DIR`` is always a fresh temp directory so a test can
    never read or write a real SmoothCast config.
    """
    from concurrent.futures import ThreadPoolExecutor, wait as wait_futures

    import capability_gate
    import command_trace
    import fingerprint
    import install_store
    import low_end_policy
    import media_probe_runner
    import picture_adjustments
    import receiver_memory
    import room_events
    import secrets
    import session_plan
    import settings
    import task_runtime
    from queue_component import QueueComponent

    config_dir = Path(tempfile.mkdtemp(prefix="smoothcast-test-config-"))
    atexit.register(shutil.rmtree, config_dir, ignore_errors=True)
    return {
        **cast_path_helpers(),
        "capability_gate": capability_gate,
        "command_trace": command_trace,
        "fingerprint": fingerprint,
        "install_store": install_store,
        "room_events": room_events,
        "secrets": secrets,
        "low_end_policy": low_end_policy,
        "media_probe_runner": media_probe_runner,
        "picture_adjustments": picture_adjustments,
        "receiver_memory": receiver_memory,
        "session_plan": session_plan,
        "settings": settings,
        "task_runtime": task_runtime,
        "QueueComponent": QueueComponent,
        "ThreadPoolExecutor": ThreadPoolExecutor,
        "wait_futures": wait_futures,
        "CONFIG_DIR": config_dir,
    }
