#!/usr/bin/env python3
"""SmoothCast desktop UI."""
from __future__ import annotations

import startup_timeline  # first: its clock starts the startup timeline (#463)
import shutdown_plan
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk
import os
from position_tracker import PositionTracker
import pathlib
import settings
from video_settings import VideoSettings
import sys
import threading
import task_runtime
import accent
import density
import sleep_fade
import streamer
import smoothcast_assets
import stream_watchdog
import audio_monitor
import responsive_layout
import gui_test_safety
from cast_portal import PortalController
from network_activity_ui import NetworkActivityController
from cast_portal_host import PortalHostController
from cast_portal_room import PortalRoomController
from portal_upload_recovery import PortalUploadRecoveryController
from cast_portal_queue import PortalQueueController
from join_slate_ui import JoinSlateController
import version
import error_log
import desktop_failure_notice
import error_banner_ui
import selftest_hold
from cast_app_lifecycle import AppLifecycleMixin
import jank_ui
import interaction_benchmark
import local_playback
import demo_mode
import owner_arbitration
import paths
import restart_intent
import start_minimised
import startup_cleanup
# cast_widgets still configures the GLib dispatchers and profile path on import, and owns
# the drawing widgets and CSS that die with GTK; the aliases come from their GTK-free homes.
from cast_widgets import CSS, load_config, LevelMeter, PreviewScreen
from config_persistence import save_config
from smoothcast_assets import APP_ID, APP_NAME, ICON_NAME
from ui_async import Async
from cast_ui import UiMixin
from cast_settings import SettingsCardController
from cast_discovery import DeviceDiscoveryController
from cast_queue import QueueController
from cast_remote_url import RemoteUrlCastMixin
from queue_component import QueueComponent
from music_import_ui import MusicImportController
from playlist_ui import PlaylistController
from queue_prewarm_ui import QueuePrewarmController
from queue_row_ui import QueueItem, QueueRowController
from cast_retry_ui import RetryController
from cast_session import SessionMixin
from cast_av import AvController
from cast_subtitle_files import SubtitleFileController
from cast_lifecycle import LifecycleController
from cast_lifecycle_actions import LifecycleActionsController
from cast_ui_timers import UiTimerController
from find_ui import FindController
from cast_subtitles import SubtitleController
from cast_audio_sync import AudioSyncController
from room_checkpoint_ui import RoomCheckpointController
from room_service import RoomService
from operation_state import OperationState
from playback_status_state import PlaybackStatusState
from device_catalog_state import DeviceCatalogState
from preview_state import PreviewField, PreviewState
import room_events


def _log_glib_failure(message, **kw):
    error_log.log(message, code="runtime.glib_callback_failed", **kw)


class MainWindow(UiMixin, SessionMixin, RemoteUrlCastMixin, Adw.ApplicationWindow):
    def __init__(self, app) -> None:
        super().__init__(application=app)
        self._queue_component = QueueComponent()
        self._room_service = RoomService(queue_store=room_events.store_for(self))
        self._operation_state = OperationState()
        self._playback_status = PlaybackStatusState()
        self._device_catalog = DeviceCatalogState()
        self._preview_state = PreviewState()
        self._retry = RetryController(self)
        self._portal_queue = PortalQueueController.install(self)
        self._lifecycle = LifecycleController.install(self)
        self._lifecycle_actions = LifecycleActionsController.install(self)
        self._queue_ctl = QueueController.install(self, QueueItem)
        self._av = AvController.install(self)
        self._playlist_ctl = PlaylistController.install(self)
        self._queue_rows = QueueRowController.install(self)
        self._queue_prewarm = QueuePrewarmController.install(self)
        self._music_import = MusicImportController.install(self)
        self._discovery = DeviceDiscoveryController.install(self)
        self._ui_timers = UiTimerController(self)
        self._start_window_timers = self._ui_timers._start_window_timers
        self._publish_core_status = self._ui_timers._publish_core_status
        self._mesh_heartbeat_tick = self._ui_timers._mesh_heartbeat_tick
        self._bind_surface_resize = self._ui_timers._bind_surface_resize
        self._queue_reflow = self._ui_timers._queue_reflow
        self._flush_reflow = self._ui_timers._flush_reflow
        self._on_mapping_change = self._ui_timers._on_mapping_change
        self._ui_playing = self._ui_timers._ui_playing
        self._set_ui_timer = self._ui_timers._set_ui_timer
        self._sync_ui_timers = self._ui_timers._sync_ui_timers
        self._resume_seek_tick = self._ui_timers._resume_seek_tick
        self._cancel_seek_resume = self._ui_timers._cancel_seek_resume
        self._hidden_watchdog_tick = self._ui_timers._hidden_watchdog_tick
        self._scheduled_sleep_tick = self._ui_timers._scheduled_sleep_tick
        self._scheduled_fade_tick = self._ui_timers._scheduled_fade_tick
        self._stop_ui_timers = self._ui_timers._stop_ui_timers
        self._sleep_timer = self._ui_timers._sleep_timer
        self._sleep_tick = self._ui_timers._sleep_tick
        self._sleep_stop_url_cast = self._ui_timers._sleep_stop_url_cast
        self._portal_ctl = PortalController(self)
        self._refresh_portal = self._portal_ctl._refresh_portal
        self._stop_portal = self._portal_ctl._stop_portal
        self._portal_dispatch = self._portal_ctl._portal_dispatch
        self._portal_handle = self._portal_ctl._portal_handle
        self._portal_room = PortalRoomController(self)
        self._show_portal_qr = self._portal_room._show_portal_qr
        self._copy_portal_link = self._portal_room._copy_portal_link
        self._refresh_portal_qr = self._portal_room._refresh_portal_qr
        self.reload_house_services = self._portal_room.reload_house_services
        self._sync_portal_activity_timer = self._portal_room._sync_portal_activity_timer
        self._portal_apply_music_autogain = self._portal_room._portal_apply_music_autogain
        self._portal_apply_command = self._portal_room._portal_apply_command
        self._rename_portal_room = self._portal_room._rename_portal_room
        self._publish_portal_status = self._portal_room._publish_portal_status
        self._portal_upload_target = self._portal_room._portal_upload_target
        self._portal_host = PortalHostController(self)
        self._sync_host_setting_widgets = self._portal_host._sync_host_setting_widgets
        self._attach_update_runner = self._portal_host._attach_update_runner
        self._portal_timing = self._portal_host._portal_timing
        self._shutdown_plan = self._portal_host._shutdown_plan
        self._finish_shutdown = self._portal_host._finish_shutdown
        self._stop_house_services = self._portal_host._stop_house_services
        self._ensure_library_indexer = self._portal_host._ensure_library_indexer
        self._ensure_mesh_library = self._portal_host._ensure_mesh_library
        self.on_library_folders_changed = self._portal_host.on_library_folders_changed
        self._portal_revoke_selected = self._portal_host._portal_revoke_selected
        self._portal_toggle_lock = self._portal_host._portal_toggle_lock
        self._sync_room_lock = self._portal_host._sync_room_lock
        self._portal_confirm_end_access = self._portal_host._portal_confirm_end_access
        self._portal_end_guest_access = self._portal_host._portal_end_guest_access
        self._sync_portal_guest_roster = self._portal_host._sync_portal_guest_roster
        self._refresh_portal_activity = self._portal_host._refresh_portal_activity
        self._upload_recovery = PortalUploadRecoveryController(self)
        self._reconcile_portal_casts = self._upload_recovery.reconcile  # #691
        self._retry_portal_cast = self._upload_recovery.retry
        self._network_activity = NetworkActivityController(self)
        self._build_network_activity_card = self._network_activity._build_network_activity_card  # #691
        self._refresh_network_activity = self._network_activity._refresh_network_activity
        self._settings_card = SettingsCardController(self)
        self._build_settings_card = self._settings_card._build_settings_card  # #691
        self._sleep_fade_tick = self._settings_card._sleep_fade_tick
        self._subtitle_files = SubtitleFileController(self)
        self._subs_file_chosen = self._subtitle_files.subs_file_chosen  # #691
        self._drop_subtitle = self._subtitle_files.drop_subtitle
        self._timed_subtitle_preview = self._subtitle_files._timed_subtitle_preview
        self._join_slate = JoinSlateController(self)
        self._join_slate_observe = self._join_slate._join_slate_observe  # #691
        self._join_slate_showing = self._join_slate._join_slate_showing
        self._join_slate_clear_now = self._join_slate._join_slate_clear_now
        self._find = FindController(self)
        self.action_find_house = self._find.action_find_house  # #691
        self._house_search = self._find.house_search
        self._room_checkpoint_ui = RoomCheckpointController(self)
        self._offer_room_recovery = self._room_checkpoint_ui.offer_recovery  # #691
        self._recover_room_checkpoint = self._room_checkpoint_ui.recover
        self._discard_room_checkpoint = self._room_checkpoint_ui.discard
        self._subtitles = SubtitleController(self)
        self._on_burn = self._subtitles._on_burn  # bound before the settings card connects it (#691)
        self._adjust_subtitle_delay = self._subtitles._adjust_subtitle_delay
        self._adjust_audio_delay = AudioSyncController(self).adjust  # lip-sync nudge (#113, #691)
        self._retry_action = self._retry.action  # (label, callback) | None (#13, #691)
        self.app = app
        self.cfg = load_config()
        self.connect("notify::is-active", self._refresh_config_on_focus)
        self.session: streamer.Session | None = None
        self.media: streamer.MediaInfo | None = None
        # A remote URL cast has no local Session. Remember the exact URL we sent
        # so the sleep timer can stop our own stream but never a replacement.
        self._sleep_fader = sleep_fade.make_fader(Async.run)
        self._dlna_cancel: threading.Event | None = None
        self._scan_again = False
        self.tracker = PositionTracker()
        self._volume_job: int | None = None
        self._volume_target: str | None = None
        self._volume_user_ts = 0.0
        self._syncing = False
        self._subs_cache: tuple[str, str | None] = ("", None)
        self._hover_time: float | None = None
        self._finished_handled = False
        self._closing = False
        self._timers_enabled = False
        self._timer_ids: dict[str, int] = {}
        self._timer_periods: dict[str, int | None] = {}
        self._reflow_source: int | None = None
        self._seek_idle_source: int | None = None
        self.connect("realize", self._bind_surface_resize)
        self.connect("map", self._on_mapping_change)
        self.connect("unmap", self._on_mapping_change)
        self._portal = None
        self._portal_ip: str | None = None
        self._cast_starting = False
        self._closing_hold = False
        self._last_state = "IDLE"
        self._play_icon_name = "media-playback-start-symbolic"
        self.meter: LevelMeter | None = None
        self.preview: PreviewScreen | None = None
        self.monitor: audio_monitor.AudioMonitor | None = None
        self._mon_path: pathlib.Path | None = None
        self._mon_chain: list[str] = []
        self.console_lines: list[str] = []
        self.update_notice: str | None = None
        self.local_playback = local_playback.LocalPlayback()
        self._media_cache: dict[str, tuple[tuple[int, int], streamer.MediaInfo]] = {}
        self._preflight_ok: set[tuple] = set()  # successful source/caption fingerprints

        # GTK4/Wayland controls window placement; avoid the removed Gtk3
        # move()/get_position() APIs and never force a fullscreen-sized minimum.
        display = Gdk.Display.get_default()
        monitors = display.get_monitors() if display else None
        monitor = monitors.get_item(0) if monitors and monitors.get_n_items() else None
        geometry = monitor.get_geometry() if monitor else None
        _window = settings.WindowSettings.from_config(self.cfg)
        self._startup_width, self._startup_height = responsive_layout.window_size(
            _window.width, _window.height,
            geometry.width if geometry else None,
            geometry.height if geometry else None,
        )
        self.set_default_size(self._startup_width, self._startup_height)
        self._last_normal_size = (self._startup_width, self._startup_height)
        self.set_size_request(360, 320)
        self._layout_state = None
        self._build_ui()
        self._refresh_responsive_layout()
        self._flush_stale_state()
        self._offer_room_recovery()
        self._refresh_direct_note()
        self.connect("close-request", self._on_close)
        self._install_shortcuts()
        self._apply_color_scheme()
        self._refresh_controls()

    @property
    def queue(self) -> list[str]:
        return self._queue_component.paths

    @queue.setter
    def queue(self, value: list[str]) -> None:
        # RoomService and GTK share the QueueStore; update its live-list pointer
        # under the same lock used by room commands when restore/shuffle replaces it.
        lock = getattr(getattr(self, "_room_service", None), "_lock", None)
        if lock is not None:
            with lock:
                self._queue_component.paths = value
                store = getattr(self, "_queue_store", None)
                if store is not None:
                    store.sync(value)
            return
        self._queue_component.paths = value
        store = getattr(self, "_queue_store", None)
        if store is not None:
            store.sync(value)

    @property
    def queue_durations(self) -> dict[str, float]:
        return self._queue_component.durations

    @queue_durations.setter
    def queue_durations(self, value: dict[str, float]) -> None:
        self._queue_component.durations = value

    @property
    def selected_index(self) -> int | None:
        return self._queue_component.selected_index

    @selected_index.setter
    def selected_index(self, value: int | None) -> None:
        self._queue_component.selected_index = value

    @property
    def busy(self) -> bool:
        return self._operation_state.busy

    @busy.setter
    def busy(self, value: bool) -> None:
        self._operation_state.busy = bool(value)

    @property
    def poll_busy(self) -> bool:
        return self._operation_state.poll_busy

    @poll_busy.setter
    def poll_busy(self, value: bool) -> None:
        self._operation_state.poll_busy = bool(value)

    @property
    def scan_busy(self) -> bool:
        return self._operation_state.scan_busy

    @scan_busy.setter
    def scan_busy(self, value: bool) -> None:
        self._operation_state.scan_busy = bool(value)

    @property
    def device_state(self) -> str:
        return self._playback_status.device_state

    @device_state.setter
    def device_state(self, value: str) -> None:
        self._playback_status.device_state = value

    @property
    def device_info(self) -> dict | None:
        return self._playback_status.device_info

    @device_info.setter
    def device_info(self, value: dict | None) -> None:
        self._playback_status.device_info = value

    @property
    def external(self) -> bool:
        return self._playback_status.external

    @external.setter
    def external(self, value: bool) -> None:
        self._playback_status.external = bool(value)

    @property
    def now_playing(self) -> str | None:
        return self._playback_status.now_playing

    @now_playing.setter
    def now_playing(self, value: str | None) -> None:
        self._playback_status.now_playing = value

    @property
    def _url_cast_url(self) -> str | None:
        return self._playback_status.url_cast_url

    @_url_cast_url.setter
    def _url_cast_url(self, value: str | None) -> None:
        self._playback_status.url_cast_url = value

    @property
    def _url_cast_seen(self) -> bool:
        return self._playback_status.url_cast_seen

    @_url_cast_seen.setter
    def _url_cast_seen(self, value: bool) -> None:
        self._playback_status.url_cast_seen = bool(value)

    @property
    def _stream_watchdog(self) -> stream_watchdog.StreamWatchdog:
        return self._playback_status.stream_watchdog

    @property
    def ab_repeat(self) -> object:
        return self._playback_status.ab_repeat

    @property
    def devices(self) -> list:
        return self._device_catalog.devices

    @devices.setter
    def devices(self, value: list) -> None:
        self._device_catalog.devices = value

    @property
    def dlna_devices(self) -> list:
        return self._device_catalog.dlna_devices

    @dlna_devices.setter
    def dlna_devices(self, value: list) -> None:
        self._device_catalog.dlna_devices = value

    @property
    def _dlna_by_key(self) -> dict:
        return self._device_catalog.dlna_by_key

    @_dlna_by_key.setter
    def _dlna_by_key(self, value: dict) -> None:
        self._device_catalog.dlna_by_key = value

    # Pre-cast preview state lives in the GTK-free PreviewState; these
    # descriptors keep the legacy attribute names the controllers already use.
    _preview_path = PreviewField("path")
    _preview_position = PreviewField("position")
    _preview_generation = PreviewField("generation")
    _preview_pending = PreviewField("pending")
    _preview_busy = PreviewField("busy", bool)
    _preview_timer_id = PreviewField("timer_id")
    _preview_sparse = PreviewField("sparse", bool)
    _preview_fast = PreviewField("fast", bool)
    _preview_inflight_sparse = PreviewField("inflight_sparse", bool)
    _preview_head = PreviewField("head")
    _preview_shown = PreviewField("shown")
    _local_video_path = PreviewField("local_video_path")
    _local_start_pending = PreviewField("local_start_pending")


class CastControlApp(AppLifecycleMixin, jank_ui.JankMonitorMixin,
                     interaction_benchmark.InteractionBenchmarkMixin, Adw.Application):
    def __init__(self, *, selftest: bool = False) -> None:
        if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            raise RuntimeError("Refusing a GTK application inside pytest")
        if selftest and not gui_test_safety.is_isolated_gui_test():
            raise RuntimeError(gui_test_safety.refusal())
        flags = Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        if selftest or demo_mode.active():
            # Self-tests and the demo must not activate an already-running user instance.
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        self.window: MainWindow | None = None
        self.selftest = selftest
        self.selftest_failed = False
        # Set when the window could not be built: this process must then end
        # instead of holding the application id with nothing on screen.
        self.fatal = False
        self._startup_report: startup_cleanup.CleanupReport | None = None
        self._startup_reported = False
        self._startup_cleanup_started = False
        self._startup_cleanup_error: str | None = None
        self._pending_files: list[str] = []
        self._mpris = None
        self._paint_handler: int | None = None
        self._launch_window_mode = "show"
        # Identity captured before checkout changes; never swap modules live.
        self._run_revision = version.RUNNING_REVISION
        self._noticed_runtime_key: tuple[str | None, str | None] | None = None
        self._failure_bridge: desktop_failure_notice.DesktopFailureBridge | None = None
        self.jank_monitor = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        _start_install_store()  # primary only: forwarding launches never record a start (#3349)
        # Primary-only and before MainWindow; never stop the active user's cast.
        if not self.selftest and not demo_mode.active():
            # Demo skips recovery: it scans /proc and could stop the user's real helpers.
            shutdown_plan.begin_ledger()  # previous exit clean? (#465)
        GLib.set_prgname(APP_ID)
        Gtk.Window.set_default_icon_name(ICON_NAME)
        # Icon resolves from a built wheel, not a checkout's data/.
        _icon = smoothcast_assets.icon_path()
        try:
            if _icon.is_file():
                Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
                    str(_icon.parent)
                )
        except Exception:  # noqa: BLE001 - an icon-theme failure only loses the icon
            pass
        error_log.install_excepthook()
        # Desktop failures go to the GTK main context, never from workers.
        self._failure_bridge = desktop_failure_notice.DesktopFailureBridge(
            schedule=GLib.idle_add, present=self._present_unexpected_failure,
            alive=self._failure_notice_available, log_glib=_log_glib_failure,
        )
        self._failure_bridge.install_hooks()
        # Stop accepting queued work and discard callbacks after GTK exits.
        self.connect("shutdown", self._shutdown_async_work)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._accent_provider: Gtk.CssProvider | None = None
        self.apply_accent(load_config().get("accent"))
        self._density_provider: Gtk.CssProvider | None = None
        self.apply_density(load_config().get("density"))
        self._register_actions()
        self.set_accels_for_action("app.open", ["<Control>o"])
        self.set_accels_for_action("app.add-files", ["<Control>a"])
        self.set_accels_for_action("app.shortcuts", ["<Control>question"])
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("app.stop-stream", ["<Control>w"])
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def apply_accent(self, preset) -> None:
        """Layer the accent override over the base stylesheet; the default removes it (#135)."""
        display = Gdk.Display.get_default()
        if self._accent_provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self._accent_provider)
            self._accent_provider = None
        css = accent.css_for(preset)
        if css:
            provider = Gtk.CssProvider()
            provider.load_from_data(css)
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
            )
            self._accent_provider = provider

    def apply_density(self, value) -> None:
        """Layer the density override over the stylesheet; comfortable removes it (#136)."""
        display = Gdk.Display.get_default()
        if self._density_provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self._density_provider)
            self._density_provider = None
        css = density.css_for(value)
        if css:
            provider = Gtk.CssProvider()
            provider.load_from_data(css)
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2
            )
            self._density_provider = provider

    def _register_actions(self) -> None:
        def simple(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

        simple("open", lambda *a: self._window().action_open())
        simple("play-locally", lambda *a: self._window()._play_locally())
        simple("add-files", lambda *a: self._window().action_add_files())
        simple("find-house", lambda *a: self._window().action_find_house())
        simple("stop-stream", lambda *a: self._window().action_stop())
        simple("fullscreen", lambda *a: self._window()._toggle_fullscreen())
        simple("loop", lambda *a: self._window()._toggle_loop())
        simple("custom-speed", lambda *a: self._window().action_custom_speed())
        simple("loop-all", lambda *a: self._window()._toggle_loop_all())
        simple("subtitle-earlier", lambda *a: self._window()._adjust_subtitle_delay(-1))
        simple("subtitle-later", lambda *a: self._window()._adjust_subtitle_delay(1))
        simple("subtitle-reset", lambda *a: self._window()._adjust_subtitle_delay(0))
        simple("audio-earlier", lambda *a: self._window()._adjust_audio_delay(-1))
        simple("audio-later", lambda *a: self._window()._adjust_audio_delay(1))
        simple("audio-reset", lambda *a: self._window()._adjust_audio_delay(0))
        simple("shuffle-queue", lambda *a: self._window()._shuffle_queue())
        simple("save-playlist", lambda *a: self._window()._save_playlist())
        simple("load-playlist", lambda *a: self._window()._load_playlist())
        simple("theater", lambda *a: self._window()._toggle_theater())
        simple("auto-shutdown", lambda *a: self._window()._toggle_auto_shutdown())
        simple("auto-theme", lambda *a: self._window()._toggle_auto_theme())
        for s in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            simple(f"speed-{str(s).replace('.','_')}", lambda *a, sp=s: self._window()._set_speed(sp))
        for m in (0, 15, 30, 45, 60):
            simple(f"sleep-{m}", lambda *a, mm=m: self._window()._sleep_timer(mm))
        simple("shortcuts", lambda *a: self._window().action_shortcuts())
        simple("preferences", lambda *a: self._window().action_preferences())
        simple("save-diagnostics", lambda *a: self._window().action_save_diagnostics())
        simple("report-problem", lambda *a: self._window().action_report_problem())
        simple("open-url", lambda *a: self._window()._open_url())
        simple("add-youtube", lambda *a: self._window()._add_youtube())
        simple("screenshot", lambda *a: self._window()._screenshot())
        simple("benchmark", lambda *a: self._window().action_benchmark())
        simple("clear-recents", lambda *a: self._window()._clear_recents())
        simple("favourite", lambda *a: self._window()._toggle_favourite())
        simple("bookmark-add", lambda *a: self._window()._add_bookmark())
        chapter_action = Gio.SimpleAction.new("chapter-jump", GLib.VariantType.new("i"))
        chapter_action.connect("activate", lambda _action, value: self._window()._jump_to_chapter(value.get_int32()))
        self.add_action(chapter_action)
        simple("pin-receiver", lambda *a: self._window()._toggle_device_favourite())
        simple("clear-history", lambda *a: self._window()._clear_watch_history())
        simple("clear-favourites", lambda *a: self._window()._clear_favourites())
        simple("clear-bookmarks", lambda *a: self._window()._clear_bookmarks())
        simple("about", lambda *a: self._window().action_about())
        simple("quit", lambda *a: self._window().close())
        for index in range(8):
            action = Gio.SimpleAction.new(f"recent-{index}", None)
            action.connect("activate", lambda _a, _p, i=index: self._window().open_recent(i))
            self.add_action(action)
        for index in range(16):
            action = Gio.SimpleAction.new(f"favourite-{index}", None)
            action.connect("activate", lambda _a, _p, i=index: self._window()._open_favourite(i))
            self.add_action(action)
        for index in range(64):
            action = Gio.SimpleAction.new(f"bookmark-{index}", None)
            action.connect("activate", lambda _a, _p, i=index: self._window()._open_bookmark(i))
            self.add_action(action)
        scheme = Gio.SimpleAction.new_stateful(
            "color-scheme", GLib.VariantType.new("s"), GLib.Variant("s", "prefer-dark")
        )
        scheme.connect("activate", self._activate_scheme)
        self.add_action(scheme)
        self.scheme_action = scheme

    def _activate_scheme(self, action, parameter) -> None:
        value = parameter.get_string()
        action.set_state(GLib.Variant("s", value))
        window = self.window
        if window is not None:
            window.cfg["color_scheme"] = value
            # An explicit choice overrides the time-based schedule.
            window.cfg["auto_theme"] = False
            save_config(window.cfg)
            window._apply_color_scheme()


    def _window(self) -> MainWindow:
        window = self.window
        if window is None:
            try:
                window = MainWindow(self)
            except Exception as exc:  # noqa: BLE001 - report, release the app id and fail loudly
                # A window that cannot be built must never leave this process as
                # a windowless D-Bus primary: every later launch would forward
                # here and show nothing. Fail loudly and release the app id.
                self.fatal = True
                print(f"{APP_NAME} could not build its window: {exc}", file=sys.stderr)
                GLib.idle_add(self._quit_fatal)
                raise
            self.window = window
            window.connect("map", self._watch_first_paint)
            startup_timeline.mark("window_built")
            self.scheme_action.set_state(GLib.Variant("s", window.cfg["color_scheme"]))
        return window


    def _quit_fatal(self) -> bool:
        """End a process whose window failed so the next launch can take over."""
        self.quit()
        return False


    def do_activate(self) -> None:
        startup_timeline.mark("activate")
        window = self._window()
        self._show_launch_window(window)
        self._publish_activation_ready()
        self._show_stale_runtime_notice(window)
        startup_timeline.mark("presented")
        self._start_startup_cleanup(window)
        if self._pending_files:
            window.open_paths(self._pending_files)
            self._pending_files = []

    def _start_startup_cleanup(self, window: MainWindow) -> None:
        """Recover old helpers after the window is visible; report on GTK idle."""
        if self.selftest or demo_mode.active() or self._startup_cleanup_started:
            return
        self._startup_cleanup_started = True

        def recover(scope: task_runtime.Scope) -> None:
            try:
                # Consume first: the one-use intent must be spent even when the
                # preference already keeps streams, or it lingers for a later restart.
                bounced = restart_intent.consume(paths.cache_dir())
                keep_streaming = bool(load_config().get("keep_streaming", True)) or bounced
                self._startup_report = startup_cleanup.cleanup_before_window(
                    keep_streaming=keep_streaming,
                )
            except Exception as exc:  # noqa: BLE001 - recovery must not prevent app use
                self._startup_cleanup_error = str(exc)[:200]
            if not scope.cancelled:
                GLib.idle_add(self._report_startup_cleanup, window)

        runtime = task_runtime.shared()
        runtime.spawn_daemon("startup-recovery", runtime.scope(), recover,
                             thread_name="smoothcast-startup-recovery")

    def _report_startup_cleanup(self, window: MainWindow) -> bool:
        """Project the completed background recovery onto the current window."""
        if self._startup_reported or window._closing or self.window is not window:
            return False
        self._startup_reported = True
        if self._startup_cleanup_error:
            message = f"Startup recovery failed: {self._startup_cleanup_error}"
            print(message, file=sys.stderr)
            window._console(message)
            return False
        report = self._startup_report
        if report is None:
            return False
        if report.stopped:
            window.toast(f"Recovered {len(report.stopped)} old SmoothCast helper(s)")
        if report.stopped or report.files_removed or report.temp_dirs_removed:
            window._console(
                f"Startup recovery: {len(report.stopped)} old helper(s) stopped, "
                f"{report.files_removed} stream file(s) and "
                f"{report.temp_dirs_removed} meter directory/directories removed"
            )
        for warning in report.errors:
            window._console(f"Startup recovery warning: {warning}")
        return False
    def _watch_first_paint(self, window: MainWindow) -> None:
        clock = window.get_frame_clock()
        if clock is not None and self._paint_handler is None:
            self._paint_handler = clock.connect("after-paint", self._after_first_paint, window)

    def _after_first_paint(self, clock, window: MainWindow) -> None:
        clock.disconnect(self._paint_handler)
        startup_timeline.mark("first_frame")
        self._publish_live_build()
        GLib.idle_add(self._guard_glib(self._after_paint_idle), window)

    def _after_paint_idle(self, window: MainWindow) -> bool:
        startup_timeline.mark_idle()
        self._start_jank_monitor()
        self._run_interaction_benchmark()
        error_banner_ui.announce_store_notice(window)  # once, not a silent reset
        GLib.idle_add(self._guard_glib(self._start_optional_services), window,
                      priority=GLib.PRIORITY_LOW)
        return False

    def _start_optional_services(self, window: MainWindow) -> bool:
        if self.selftest:
            return self._selftest_quit()
        if window._closing:
            return False
        import mpris
        import sc_core

        window._start_window_timers()
        # Always-on house coordinator: keeps the mesh alive on a private LAN so
        # nodes and web clients join automatically, even from a bare ZIP run.
        sc_core.start(window)
        # Benchmark FFmpeg only after first paint, off GTK and at low priority.
        import low_end_policy
        low_end_policy.schedule_probe(enabled=VideoSettings.from_config(window.cfg).quality_auto)
        self._mpris = mpris.start(window)
        if self._mpris is not None:
            window._sync_ui_timers()
        if (not getattr(sys, "frozen", False)
                and settings.UpdateSettings.from_config(window.cfg).check_releases):
            runtime = task_runtime.shared()
            scope = runtime.scope(deadline=120.0)
            self._release_check_scope = scope
            future = runtime.submit(
                "network", scope, lambda task_scope: self._background_update(task_scope))
            if future is None:
                scope.cancel()
                self._release_check_scope = None
            else:
                future.add_done_callback(lambda _future: self._clear_release_check_scope(scope))
        return False


    def _clear_release_check_scope(self, scope: task_runtime.Scope) -> None:
        if getattr(self, "_release_check_scope", None) is scope:
            self._release_check_scope = None


    def _shutdown_async_work(self, _app) -> None:
        scope = getattr(self, "_release_check_scope", None)
        if scope is not None:
            scope.cancel()
        Async.shutdown()

    def _reload_services(self) -> bool:
        """Bounce background services in place; playback is never interrupted.

        A relaunch of ``sc.py`` while SmoothCast runs reaches here so a changed
        checkout or settings take effect. Only the room, mesh, library indexer,
        heartbeat and MPRIS are restarted: the active cast, session and tracker
        are untouched, so the film keeps playing.
        """
        window = self.window
        if window is None or window._closing:
            return False
        # Before the first window timers run there is nothing to bounce; a cold
        # start has already started every service.
        if not getattr(window, "_timers_enabled", False):
            return False
        try:
            window.reload_house_services()
            window.toast("Services restarted; playback continues")
        except Exception as exc:  # a failed bounce must never disturb the session  # noqa: BLE001 - a failed service bounce must never disturb the session
            error_log.log(f"Service restart failed: {exc}", code="runtime.service_restart_failed")
        self._restart_mpris()
        return False


    def _background_update(self, scope: task_runtime.Scope) -> None:
        cfg = getattr(self.window, "cfg", None) or {}
        from update_control import check_release

        update = settings.UpdateSettings.from_config(cfg)
        notice = check_release(
            pathlib.Path(__file__).resolve().parent.parent,
            enabled=update.check_releases,
            verify=update.verify_release,
            channel=update.channel,
        )
        if notice and not scope.cancelled:
            # All GTK work stays on the main loop; the version displayed in
            # the title remains the imported *running* release until restart.
            GLib.idle_add(self._guard_glib(self._present_update_notice), notice)


    def _selftest_quit(self) -> bool:
        try:
            marks = startup_timeline.snapshot()["marks_ms"]
            if not 0 <= marks.get("first_frame", -1) <= marks.get("interactive", -1):
                raise RuntimeError("No painted, interactive window")
            print(f"SELFTEST: startup {marks}")
            print("SELFTEST: window built successfully")
            # Only the private Xvfb self-test reaches here. Prove the real
            # Adw.Toast creation works, and repeated faults do not flood it.
            bridge = self._failure_bridge
            if bridge is None:
                raise RuntimeError("desktop failure bridge not installed")
            observed = []
            original_present = bridge._present

            def checked_present(failure):
                original_present(failure)
                observed.append(failure)

            bridge._present = checked_present
            injected = RuntimeError("private /home/agent/secret.mkv")
            if not bridge.report(injected) or bridge.report(injected):
                raise RuntimeError("failure notification was not rate limited")
            # The scripted journey must not stall the main loop (#442).
            self._check_jank_gate()
            GLib.idle_add(self._finish_selftest_failures, observed)
        except Exception as exc:  # pragma: no cover - defensive  # noqa: BLE001 - self-test reports any failure and fails the run
            self.selftest_failed = True
            self._stop_jank_monitor()
            print(f"SELFTEST FAILED: {exc}", file=sys.stderr)
            self.quit()
        return False

    def _finish_selftest_failures(self, observed) -> bool:
        try:
            if len(observed) != 1 or "private" in observed[0].message:
                raise RuntimeError("expected one civil desktop failure toast")
            print("SELFTEST: desktop failure toast was civil and rate limited")
            error_banner_ui.show_details(self.window, observed[0], retry=("Try again", lambda: None))
            print("SELFTEST: failure details dialog built")
        except Exception as exc:  # noqa: BLE001 - self-test reports any failure and fails the run
            self.selftest_failed = True
            print(f"SELFTEST FAILED: {exc}", file=sys.stderr)
        finally:
            selftest_hold.quit_when_released(self)  # bounded; quits at once by default
        return False

    def do_open(self, files, n_files, _hint) -> None:
        startup_timeline.mark("activate")
        paths = []
        for index in range(n_files):
            path = files[index].get_path()
            if path:
                paths.append(path)
        window = self._window()
        self._show_launch_window(window)
        self._show_stale_runtime_notice(window)
        startup_timeline.mark("presented")
        if paths:
            window.open_paths(paths)


    def do_command_line(self, command_line) -> int:
        raw = command_line.get_arguments()[1:]
        # For GApplication's forwarded command lines, get_cwd() refers to
        # the invoking process, not the already-running GUI. Using Path.cwd()
        # here could open a same-named decoy file from the checkout.
        caller = command_line.get_cwd()
        caller_dir = pathlib.Path(os.fsdecode(caller)) if caller else pathlib.Path.cwd()
        action = None
        reload_services = False
        paths: list[str] = []
        index = 0
        while index < len(raw):
            argument = raw[index]
            if argument == "--action" and index + 1 < len(raw):
                action = raw[index + 1]
                index += 2
                continue
            if argument == "--reload-services":
                # A relaunch of sc.py asks the primary to bounce its services
                # in place; playback is never interrupted (see _reload_services).
                reload_services = True
                index += 1
                continue
            if argument.startswith("file://"):
                # A malformed or non-local URI must not abort the whole command
                # line (activation, action and valid neighbours would be lost).
                try:
                    converted = GLib.filename_from_uri(argument)
                except (GLib.Error, ValueError):
                    converted = None
                host = getattr(converted, "hostname", None)
                remote = isinstance(host, str) and host not in ("", "localhost")
                if converted is not None and converted[0] and not remote:
                    paths.append(converted[0])
            elif argument and not argument.startswith("-"):
                try:
                    candidate = pathlib.Path(argument).expanduser()
                    if not candidate.is_absolute():
                        candidate = caller_dir / candidate
                    if candidate.is_file():
                        paths.append(str(candidate.resolve()))
                except (OSError, RuntimeError, ValueError):
                    # A malformed argument must not prevent a valid neighbour
                    # from opening or cause a fallback to the checkout cwd.
                    pass
            index += 1
        # do_activate consumes the launch intent once before files are opened.
        self._launch_window_mode = start_minimised.intent(raw, window_exists=self.window is not None)
        self.activate()
        window = self._window()
        if paths:
            window.open_paths(paths)
        if action:
            GLib.timeout_add(250, self._guard_glib(
                lambda: (window.perform_action(action), False)[1]
            ))
        if reload_services:
            GLib.timeout_add(250, self._guard_glib(self._reload_services))
        return 0


def _initialize_install_store(_scope) -> None:
    """Open the optional per-install database off the GTK thread.

    Storage failures never delay playback or UI. Every launch starts the
    activity recorder so cast/transcode events are kept, not only update
    activations (#2402).
    """
    try:
        import cast_app_lifecycle
        import install_store
        install_store.initialize()
        install_store.start_activity_recorder(
            after_drain=cast_app_lifecycle._sample_developer_commands)
    except Exception as exc:  # noqa: BLE001 - the optional install database must never delay playback
        print(f"Install state database unavailable: {exc}", file=sys.stderr)


def _start_install_store() -> None:
    """Primary instance only: record application_start and start the recorder off-thread."""
    runtime = task_runtime.shared()
    runtime.submit("disk", runtime.scope(deadline=300.0), _initialize_install_store)


def main() -> int:
    if sys.argv[1:] in (["--version"], ["-V"]):
        print(f"{APP_NAME} {version.label()}")
        return 0
    if sys.argv[1:2] == ["--diagnostics"]:
        # Bounded, redacted support bundle; starts no window.
        import diagnostics
        return diagnostics.main(sys.argv[2:])
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("Refusing to start GTK from pytest; run portable tests only.",
              file=sys.stderr)
        return 2
    selftest = "--self-test" in sys.argv
    if selftest and not gui_test_safety.is_isolated_gui_test():
        print(gui_test_safety.refusal(), file=sys.stderr)
        return 2
    argv = [arg for arg in sys.argv if arg != "--self-test"]
    # One owner of the receivers: refuse while the windowless core is live (#2007).
    if not selftest and not demo_mode.active() and not owner_arbitration.claim_gtk():
        print(f"{APP_NAME}: {owner_arbitration.REFUSE_GTK}", file=sys.stderr)
        return 3
    startup_timeline.mark("main")   # module imports done; GTK work starts (#2373)

    # Bytecode of retired generations is derived cache: drop it off the
    # startup path (the first run after an upgrade may delete many files).
    def prune_stale_bytecode(_scope) -> None:
        try:
            import managed_bytecode
            managed_bytecode.prune_stale(__file__, paths.cache_dir())
        except Exception as exc:  # noqa: BLE001 - a derived cache never blocks startup
            print(f"Bytecode cache cleanup skipped: {type(exc).__name__}", file=sys.stderr)

    runtime = task_runtime.shared()
    # application_start is recorded in do_startup, not here: a forwarding launch
    # (sc.py --action quit, a second click) never stops, so it must not start (#3349).
    runtime.submit("disk", runtime.scope(deadline=300.0), prune_stale_bytecode)

    # The first visible window schedules a non-blocking update check.

    app = CastControlApp(selftest=selftest)
    try:
        result = app.run(argv)
    except Exception as exc:  # pragma: no cover - defensive  # noqa: BLE001 - last-resort handler: report and exit non-zero
        print(f"Cast Control error: {exc}", file=sys.stderr)
        return 1
    if app.fatal:
        # The window was never built: report failure instead of a silent,
        # windowless process that would swallow the next launch.
        print("Cast Control stopped: the window could not be built", file=sys.stderr)
        return 1
    if selftest and result == 0:
        if app.selftest_failed:
            print("SELFTEST FAILED: completion callback raised", file=sys.stderr)
            return 1
        print("SELFTEST OK")
    return result


if __name__ == "__main__":
    sys.exit(main())
