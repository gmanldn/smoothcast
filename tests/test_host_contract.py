"""Host contract of the session engine (daemon owner plan, slice 1; Refs #2007).

SessionMixin and the mixins it composes (cast_path, cast_session_controls,
cast_ab_repeat_ui, remote_url_handoff) are GTK-free but read and write about a
hundred attributes that only MainWindow supplies today (``self._refresh_controls``
alone is called from 39 places).  A GTK-free ``HeadlessHost`` must provide the
same surface.  This test pins that surface:

* ``HOST_CONTRACT`` is the exact set of ``self.<name>`` attributes the engine
  uses but does not define itself.  It is compared for equality with a static
  scan, so a new hidden window dependency fails here until it is listed (and a
  removed one must be delisted).
* ``missing_host_attrs(host)`` is the reusable check the future HeadlessHost
  test will call.
"""
from __future__ import annotations

import ast
import pathlib
import sys

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

ENGINE_MODULES = (
    "cast_session",
    "cast_path",
    "cast_session_controls",
    "cast_ab_repeat_ui",
    "remote_url_handoff",
)

HOST_CONTRACT = frozenset({
    "_add_recent",
    "_adopting_session",
    "_apply_color_scheme",
    "_attempt_mode",
    "_build_menu",
    "_cast_feedback",
    "_cast_preflight_failed",
    "_cast_starting",
    "_cast_tried",
    "_closing",
    "_console",
    "_decoder_ladder",
    "_deferred_seek",
    "_deferred_seek_attempt",
    "_deferred_seek_ticks",
    "_deferred_seek_timer",
    "_device",
    "_device_host",
    "_dlna_cancel",
    "_dlna_renderer",
    "_external_display_clock",
    "_external_runtime",
    "_finish_delayed_close",
    "_finished_handled",
    "_force_transcode_once",
    "_frame_step",
    "_last_cast_path",
    "_local_start_pending",
    "_local_stream",
    "_local_video_path",
    "_note_device_used",
    "_notify",
    "_playback_attempt",
    "_poll_device",
    "_portal_timing",
    "_preflight_ok",
    "_preview_generation",
    "_preview_path",
    "_preview_pending",
    "_preview_position",
    "_publish_portal_status",
    "_queue_preview",
    "_rebuild_queue",
    "_record_watch",
    "_recovery_plan",
    "_refresh_controls",
    "_refresh_direct_note",
    "_remember_normal_geometry",
    "_remote_url_cast_generation",
    "_resolve_subs",
    "_restart_stop_token",
    "_restart_token",
    "_resume_monitor",
    "_retry_action",
    "_retry_in_flight",
    "_room_service",
    "_set_levels_hint",
    "_set_now_playing_labels",
    "_show_nearest_preview",
    "_start_monitor",
    "_stop_context",
    "_stop_monitor",
    "_subs_cache",
    "_syncing",
    "_toggle_local_preview",
    "_unload_local_video",
    "_update_audio_choices",
    "_update_details",
    "_update_embedded_choices",
    "_update_transport_icon",
    "_url_cast_seen",
    "_url_cast_url",
    "ab_repeat",
    "busy",
    "cfg",
    "close",
    "device_info",
    "device_state",
    "elapsed_label",
    "external",
    "fullscreen",
    "is_fullscreen",
    "is_maximized",
    "local_playback",
    "mark_a_button",
    "mark_b_button",
    "maximize",
    "media",
    "menu_button",
    "now_playing",
    "np_meta",
    "np_title",
    "open_video",
    "preview",
    "queue",
    "queue_durations",
    "remaining_label",
    "seekbar",
    "selected_index",
    "session",
    "toast",
    "tracker",
    "unfullscreen",
    "unmaximize",
})

# Attributes the engine only reads through getattr/hasattr with a fallback: a host
# may omit them, but their absence changes behaviour, so they are pinned too.
HOST_OPTIONAL = frozenset({
    "_media_cache",
    "_portal_early",
    "_portal_queue_display_names",
    "_external_duration_label",
    "devices",
})


def _scan() -> tuple[set[str], set[str]]:
    """(required, optional): direct ``self.x`` uses vs names only probed with getattr/hasattr."""
    used: set[str] = set()
    probed: set[str] = set()
    defined: set[str] = set()
    for mod in ENGINE_MODULES:
        tree = ast.parse((SRC / f"{mod}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        defined.add(item.name)
                    elif isinstance(item, ast.Assign):
                        defined.update(t.id for t in item.targets if isinstance(t, ast.Name))
            elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                  and node.value.id == "self"):
                used.add(node.attr)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                  and node.func.id in ("getattr", "hasattr", "setattr")
                  and len(node.args) > 1 and isinstance(node.args[0], ast.Name)
                  and node.args[0].id == "self" and isinstance(node.args[1], ast.Constant)
                  and isinstance(node.args[1].value, str)):
                probed.add(node.args[1].value)
    return used - defined, probed - used - defined


def missing_host_attrs(host: object) -> list[str]:
    """Contract attributes ``host`` lacks (for the future HeadlessHost test)."""
    return sorted(n for n in HOST_CONTRACT if not hasattr(host, n))


def test_contract_matches_static_scan():
    scanned, _ = _scan()
    assert scanned == set(HOST_CONTRACT), (
        f"new host dependencies: {sorted(scanned - HOST_CONTRACT)}; "
        f"no longer used: {sorted(HOST_CONTRACT - scanned)}")


def test_optional_probes_match_static_scan():
    _, optional = _scan()
    assert optional == set(HOST_OPTIONAL), (
        f"new optional probes: {sorted(optional - HOST_OPTIONAL)}; "
        f"gone: {sorted(HOST_OPTIONAL - optional)}")


def test_engine_modules_are_the_session_mixin_mro():
    import cast_session
    mods = {c.__module__ for c in cast_session.SessionMixin.__mro__ if c is not object}
    assert mods == set(ENGINE_MODULES)


def test_refresh_controls_is_part_of_contract():
    assert {"_refresh_controls", "_device", "session", "_poll_device", "_closing",
            "_rebuild_queue", "_console", "toast", "tracker", "cfg"} <= HOST_CONTRACT


def test_missing_host_attrs_reports_gaps():
    class Partial:
        session = None
        _device = None
    miss = missing_host_attrs(Partial())
    assert "_refresh_controls" in miss and "session" not in miss and "_device" not in miss
    assert missing_host_attrs(type("Full", (), {n: None for n in HOST_CONTRACT})()) == []
