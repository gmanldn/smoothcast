"""Ratchet on MainWindow-stored state (#691 audit).

Every attribute ``MainWindow`` assigns on ``self`` is listed here. A new one fails
this test, so adding window-owned state is a deliberate, reviewed decision: first
ask whether it belongs in a room store (``room_events``/``room_playback``), a
controller, or a port instead.

BUSINESS_STATE is playback/queue/device/config data that still lives on the
window and is the remaining migration target. The rest is UI wiring, timers,
controller handles and bound handlers.
"""
from __future__ import annotations

import ast
import pathlib
import textwrap
from types import SimpleNamespace

SRC = pathlib.Path(__file__).parents[1] / "src" / "cast_control.py"

BUSINESS_STATE = frozenset({
    "cfg",
    "local_playback", "media", "meter",
    "monitor", "preview", "session",
    "tracker", "update_notice",
    "_operation_state", "_playback_status", "_device_catalog", "_preview_state",
})

UI_AND_WIRING = frozenset({
    "action_find_house", "app", "console_lines", "on_library_folders_changed", "reload_house_services",
    "_queue_component",
    "_room_service",
    "_adjust_audio_delay", "_adjust_subtitle_delay", "_attach_update_runner", "_av",
    "_bind_surface_resize", "_build_network_activity_card", "_build_settings_card",
    "_cancel_seek_resume", "_cast_starting", "_closing", "_closing_hold", "_copy_portal_link",
    "_discard_room_checkpoint", "_discovery", "_dlna_cancel", "_drop_subtitle",
    "_ensure_library_indexer", "_ensure_mesh_library", "_find", "_finish_shutdown",
    "_finished_handled", "_flush_reflow", "_hidden_watchdog_tick", "_house_search",
    "_hover_time", "_join_slate", "_join_slate_clear_now", "_join_slate_observe",
    "_join_slate_showing", "_last_normal_size", "_last_state", "_layout_state", "_lifecycle",
    "_lifecycle_actions",  # controller handle: the GTK menu actions, installed beside _lifecycle (#3339)
    "_media_cache", "_mesh_heartbeat_tick",
    "_mon_chain", "_mon_path", "_music_import", "_network_activity", "_offer_room_recovery",
    "_on_burn", "_on_mapping_change", "_play_icon_name", "_playlist_ctl", "_portal",
    "_portal_apply_command", "_portal_apply_music_autogain", "_portal_confirm_end_access",
    "_portal_ctl", "_portal_dispatch", "_portal_end_guest_access", "_portal_handle",
    "_portal_host", "_portal_ip", "_portal_queue", "_portal_revoke_selected", "_portal_room", "_portal_toggle_lock", "_sync_room_lock",
    "_portal_timing", "_portal_upload_target", "_preflight_ok",
    "_publish_core_status", "_publish_portal_status", "_queue_ctl",
    "_queue_prewarm", "_queue_reflow", "_queue_rows", "_reconcile_portal_casts",
    "_recover_room_checkpoint", "_reflow_source", "_refresh_network_activity",
    "_refresh_portal", "_refresh_portal_activity", "_refresh_portal_qr", "_rename_portal_room",
    "_resume_seek_tick", "_retry", "_retry_action", "_retry_portal_cast", "_room_checkpoint_ui",
    "_scan_again", "_scheduled_fade_tick", "_scheduled_sleep_tick", "_seek_idle_source",
    "_set_ui_timer", "_settings_card", "_show_portal_qr", "_shutdown_plan", "_sleep_fade_tick",
    "_sleep_fader", "_sleep_stop_url_cast", "_sleep_tick", "_sleep_timer",
    "_start_window_timers", "_startup_height", "_startup_width", "_stop_house_services",
    "_stop_portal", "_stop_ui_timers", "_subs_cache", "_subs_file_chosen",
    "_subtitle_files", "_subtitles", "_sync_host_setting_widgets",
    "_sync_portal_activity_timer", "_sync_portal_guest_roster", "_sync_ui_timers", "_syncing",
    "_timed_subtitle_preview", "_timer_ids", "_timer_periods", "_timers_enabled", "_ui_playing",
    "_ui_timers", "_upload_recovery", "_volume_job",
    "_volume_target", "_volume_user_ts",
})


def _stored_attrs() -> set[str]:
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    return {n.attr for n in ast.walk(cls)
            if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)
            and isinstance(n.value, ast.Name) and n.value.id == "self"}


def test_no_unreviewed_state_on_main_window():
    new = _stored_attrs() - BUSINESS_STATE - UI_AND_WIRING
    assert not new, (
        f"MainWindow now stores {sorted(new)}: put it in a store/controller/port, or "
        "classify it in tests/test_main_window_state.py with a reason")


def test_allowlist_has_no_stale_entries():
    stale = (BUSINESS_STATE | UI_AND_WIRING) - _stored_attrs()
    assert not stale, f"remove from the allowlist: {sorted(stale)}"


def test_business_state_does_not_grow_past_audit():
    assert len(BUSINESS_STATE) <= 19, "business state on the window must shrink, not grow"


def test_main_window_room_service_wraps_the_live_queue_event_store():
    source = SRC.read_text(encoding="utf-8")
    assert "RoomService(queue_store=room_events.store_for(self))" in source


def test_queue_properties_forward_legacy_callers_to_the_component():
    source = SRC.read_text(encoding="utf-8")
    tree = ast.parse(source)
    window = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    names = {"queue", "queue_durations", "selected_index"}
    methods = [node for node in window.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    lines = source.splitlines()
    definitions = "\n\n".join(
        textwrap.indent("\n".join(lines[min(d.lineno for d in method.decorator_list) - 1:
                                              method.end_lineno]), "    ")
        for method in methods
    )
    namespace = {}
    exec(compile("class QueueProxy:\n" + definitions, "<queue-proxy>", "exec"), namespace)
    proxy = namespace["QueueProxy"]()
    proxy._queue_component = SimpleNamespace(paths=[], durations={}, selected_index=None)

    proxy.queue = ["film.mkv"]
    proxy.queue_durations = {"film.mkv": 90.0}
    proxy.selected_index = 0
    assert proxy.queue is proxy._queue_component.paths
    assert proxy.queue_durations == {"film.mkv": 90.0}
    assert proxy.selected_index == 0


def test_discovery_properties_forward_lists_and_lookup_to_catalog():
    source = SRC.read_text(encoding="utf-8")
    tree = ast.parse(source)
    window = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    names = {"device_info", "devices", "dlna_devices", "_dlna_by_key"}
    methods = [node for node in window.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    lines = source.splitlines()
    definitions = "\n\n".join(
        textwrap.indent("\n".join(lines[min(d.lineno for d in method.decorator_list) - 1:
                                              method.end_lineno]), "    ")
        for method in methods
    )
    namespace = {}
    exec(compile("class DiscoveryProxy:\n" + definitions, "<discovery-proxy>", "exec"), namespace)
    proxy = namespace["DiscoveryProxy"]()
    proxy._device_catalog = SimpleNamespace(devices=[], dlna_devices=[], dlna_by_key={})
    proxy._playback_status = SimpleNamespace(device_info=None)
    casts, renderers, by_key = ["cast"], ["renderer"], {"renderer-key": "renderer"}

    proxy.devices = casts
    proxy.dlna_devices = renderers
    proxy._dlna_by_key = by_key
    info = {"player_state": "PLAYING"}
    proxy.device_info = info
    assert proxy.devices is casts
    assert proxy.dlna_devices is renderers
    assert proxy._dlna_by_key is by_key
    assert proxy.device_info is info


def test_url_cast_ownership_properties_forward_to_playback_status():
    source = SRC.read_text(encoding="utf-8")
    tree = ast.parse(source)
    window = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    names = {"_url_cast_url", "_url_cast_seen"}
    methods = [node for node in window.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    lines = source.splitlines()
    definitions = "\n\n".join(
        textwrap.indent("\n".join(lines[min(d.lineno for d in method.decorator_list) - 1:
                                              method.end_lineno]), "    ")
        for method in methods
    )
    namespace = {}
    exec(compile("class PlaybackProxy:\n" + definitions, "<playback-proxy>", "exec"), namespace)
    proxy = namespace["PlaybackProxy"]()
    proxy._playback_status = SimpleNamespace(url_cast_url=None, url_cast_seen=False)

    proxy._url_cast_url = "https://media.example/movie.m3u8"
    proxy._url_cast_seen = 1
    assert proxy._url_cast_url == "https://media.example/movie.m3u8"
    assert proxy._url_cast_seen is True
    assert proxy._playback_status.url_cast_seen is True


def test_ab_repeat_is_owned_by_playback_status_state():
    source = SRC.read_text(encoding="utf-8")
    tree = ast.parse(source)
    window = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    method = next(node for node in window.body
                  if isinstance(node, ast.FunctionDef) and node.name == "ab_repeat")
    definition = textwrap.indent("\n".join(source.splitlines()[
        method.decorator_list[0].lineno - 1:method.end_lineno]), "    ")
    namespace = {}
    exec(compile("class PlaybackProxy:\n" + definition, "<playback-proxy>", "exec"), namespace)
    proxy = namespace["PlaybackProxy"]()
    value = object()
    proxy._playback_status = SimpleNamespace(ab_repeat=value)
    assert proxy.ab_repeat is value

    import ab_repeat
    import playback_status_state
    assert isinstance(
        playback_status_state.PlaybackStatusState().ab_repeat, ab_repeat.ABRepeat)


def test_stream_watchdog_property_forwards_to_playback_status():
    source = SRC.read_text(encoding="utf-8")
    tree = ast.parse(source)
    window = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    methods = [node for node in window.body
               if isinstance(node, ast.FunctionDef) and node.name == "_stream_watchdog"]
    lines = source.splitlines()
    method = methods[0]
    definition = textwrap.indent(
        "\n".join(lines[min(d.lineno for d in method.decorator_list) - 1:method.end_lineno]),
        "    ",
    )
    namespace = {}
    exec(compile("class PlaybackProxy:\n" + definition, "<watchdog-proxy>", "exec"), namespace)
    proxy = namespace["PlaybackProxy"]()
    watchdog = SimpleNamespace()
    proxy._playback_status = SimpleNamespace(stream_watchdog=watchdog)
    assert proxy._stream_watchdog is watchdog


def test_preview_descriptors_forward_to_gtk_free_state():
    import preview_state
    fields = {
        "_preview_path": "path",
        "_preview_position": "position",
        "_preview_generation": "generation",
        "_preview_pending": "pending",
        "_preview_busy": "busy",
        "_preview_timer_id": "timer_id",
        "_preview_sparse": "sparse",
        "_preview_fast": "fast",
        "_preview_inflight_sparse": "inflight_sparse",
        "_preview_head": "head",
        "_preview_shown": "shown",
        "_local_video_path": "local_video_path",
        "_local_start_pending": "local_start_pending",
    }
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    window = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    declared = {}
    for node in window.body:
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "PreviewField"
                and node.value.args and isinstance(node.value.args[0], ast.Constant)
                and isinstance(node.targets[0], ast.Name)):
            coerce = len(node.value.args) > 1 and getattr(node.value.args[1], "id", None) == "bool"
            declared[node.targets[0].id] = (node.value.args[0].value, coerce)
    assert {name: field for name, (field, _coerce) in declared.items()} == fields
    assert {name for name, (_field, coerce) in declared.items() if coerce} == {
        "_preview_busy", "_preview_sparse", "_preview_fast", "_preview_inflight_sparse"}

    proxy = type("PreviewProxy", (), {
        name: preview_state.PreviewField(field, bool if coerce else None)
        for name, (field, coerce) in declared.items()
    })()
    proxy._preview_state = preview_state.PreviewState()

    proxy._preview_path = "/film.mkv"
    proxy._preview_position = 12.5
    proxy._preview_generation = 3
    proxy._preview_pending = ("/film.mkv", 20.0, 4)
    proxy._preview_busy = 1
    proxy._preview_timer_id = 7
    proxy._preview_sparse = 1
    proxy._preview_fast = 1
    proxy._preview_inflight_sparse = 1
    proxy._preview_head = 12.0
    proxy._preview_shown = ("/film.mkv", 3, 12.0)
    proxy._local_video_path = "/film.mkv"
    proxy._local_start_pending = 5.0

    assert proxy._preview_state.path == "/film.mkv"
    assert proxy._preview_path == "/film.mkv"
    assert proxy._preview_position == 12.5
    assert proxy._preview_generation == 3
    assert proxy._preview_pending == ("/film.mkv", 20.0, 4)
    assert proxy._preview_busy is True
    assert proxy._preview_timer_id == 7
    assert proxy._preview_sparse is True
    assert proxy._preview_fast is True
    assert proxy._preview_inflight_sparse is True
    assert proxy._preview_head == 12.0
    assert proxy._preview_shown == ("/film.mkv", 3, 12.0)
    assert proxy._local_video_path == "/film.mkv"
    assert proxy._local_start_pending == 5.0


def test_preview_state_is_gtk_free_with_safe_defaults():
    import preview_state
    state = preview_state.PreviewState()
    assert state.path is None
    assert state.pending is None
    assert state.busy is False
    assert state.timer_id == 0
    assert state.sparse is False
    assert state.shown is None
    assert state.local_video_path is None
    assert state.local_start_pending is None
    module_path = pathlib.Path(preview_state.__file__)
    assert "import gi" not in module_path.read_text(encoding="utf-8")
