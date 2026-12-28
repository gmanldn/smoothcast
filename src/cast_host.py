#!/usr/bin/env python3
"""GTK-free host for the session engine (GTK retirement slice 5, #2007).

``HeadlessHost`` carries the same attribute contract ``MainWindow`` gives
``SessionMixin`` (pinned by ``tests/test_host_contract.py``) without any widget.
Every view call the engine, the portal and the queue make (refresh controls,
rebuild the queue, toast, console, now-playing labels, room labels, peer links,
mesh refresh) lands on a ``UiSink`` port. ``RecordingSink`` keeps a state
snapshot plus a bounded event log that the portal or MPRIS can read.

Nothing here changes engine behaviour. The existing GTK-free controllers
(``cast_portal_queue``, ``cast_queue``, ``queue_preview``, ``queue_prewarm_ui``,
``cast_lifecycle``, ``cast_av``, ``cast_portal``) are bound to the host through
thin adapters; only their dialog and widget halves are replaced by the sink.

Known gaps, deliberately left for later slices (see docs/GTK_RETIREMENT.md):

* Receiver status polling (``_poll_device``/``_poll_done``) is widget-heavy in
  ``cast_discovery``; the host exposes ``poll_port`` for slice 7 to fill.
* ``queue_core`` (slice 2) has not landed: queue logic comes from the existing
  ``QueueController`` methods that do not need widgets.
"""
from __future__ import annotations

import collections
import threading
import time
from typing import Any, Callable

import cast_mesh
import castctl
import config_persistence
import error_log
import device_catalog_state
import lifecycle_core
import local_playback
import operation_state
import owner_loop
import playback_status_state
import portal_host_core
import portal_room_core
import preview_state
import queue_component
import room_events
import settings
import task_runtime
import ui_async
from ui_dispatcher import CoalescingDispatcher
from position_tracker import PositionTracker
from room_service import RoomService
from ui_async import Async

import cast_av
import cast_lifecycle
import cast_portal
import cast_portal_queue
import cast_queue
import cast_retry_ui
import portal_upload_recovery
import queue_prewarm_ui
import queue_preview
import watch_recorder
from cast_session import SessionMixin


def configure_owner_dispatch() -> None:
    """Deliver background results on the owner loop unless the process already chose a dispatcher."""
    if ui_async._dispatcher is None:
        dispatcher = CoalescingDispatcher(owner_loop.idle_add)
        task_runtime.configure(dispatcher)
        ui_async.configure(dispatcher)


class UiSink:
    """Port for everything a window would draw. The base class drops it all."""

    def emit(self, kind: str, **data: Any) -> None:
        """Single funnel; subclasses record or forward it."""

    def refresh_controls(self) -> None: self.emit("refresh_controls")
    def rebuild_queue(self) -> None: self.emit("rebuild_queue")
    def toast(self, message: str, *, error: bool = False) -> None:
        self.emit("toast", message=message, error=error)
    def console(self, text: str) -> None: self.emit("console", text=text)
    def notify(self, event: str, detail: str = "") -> None:
        self.emit("notify", event=event, detail=detail)
    def now_playing(self, *, title: str | None = None, meta: str | None = None) -> None:
        self.emit("now_playing", title=title, meta=meta)
    def details(self, snapshot: object = None) -> None: self.emit("details")
    def transport(self) -> None: self.emit("transport")
    def levels_hint(self, text: str) -> None: self.emit("levels_hint", text=text)
    def room_field(self, name: str, text: str) -> None:
        self.emit("room_field", name=name, text=text)
    def room_link(self, url: str | None, note: str | None = None) -> None:
        self.emit("room_link", url=url, note=note)
    def peer_links(self, peers: list, *, available: bool, status: str | None = None) -> None:
        self.emit("peer_links", peers=list(peers), available=available, status=status)
    def mesh_refresh(self) -> None: self.emit("mesh_refresh")
    def guests(self, roster: tuple, ids: tuple) -> None:
        self.emit("guests", roster=roster, ids=ids)
    def room_lock(self, locked: bool) -> None: self.emit("room_lock", locked=bool(locked))
    def widget(self, name: str, method: str, args: tuple = ()) -> None:
        self.emit("widget", name=name, method=method)
    def setting(self, key: str, value: object = None) -> None:
        self.emit("setting", key=key, value=value)
    def quit_requested(self) -> None: self.emit("quit_requested")


class RecordingSink(UiSink):
    """Counts and last-values per event kind, a bounded log, and subscribers."""

    def __init__(self, log_size: int = 200) -> None:
        self._lock = threading.Lock()
        self.counts: collections.Counter = collections.Counter()
        self.last: dict[str, dict] = {}
        self.log: collections.deque = collections.deque(maxlen=log_size)
        self.fields: dict[str, str] = {}
        self._subscribers: list[Callable[[str, dict], None]] = []

    def subscribe(self, callback: Callable[[str, dict], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)
        return unsubscribe

    def emit(self, kind: str, **data: Any) -> None:
        with self._lock:
            self.counts[kind] += 1
            self.last[kind] = data
            if kind == "room_field":
                self.fields[data["name"]] = data["text"]
            if kind not in ("widget", "refresh_controls", "rebuild_queue"):
                self.log.append((time.time(), kind, data))
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(kind, data)
            except Exception:  # noqa: BLE001 - a bad subscriber must not break the engine
                error_log.log_throttled("host.subscriber:" + kind,
                                        error_log.site_tag("host_subscriber") + "Host view subscriber failed",
                                        code="runtime.background_job_failed")

    def snapshot(self) -> dict:
        with self._lock:
            return {"counts": dict(self.counts), "fields": dict(self.fields),
                    "last": {k: dict(v) for k, v in self.last.items()}}


class Surface:
    """Stand-in for a widget: remembers text, absorbs every other call into the sink."""

    scrubbing = False

    def __init__(self, name: str, sink: UiSink, text: str = "") -> None:
        self._name = name
        self._sink = sink
        self._text = text
        self._label = text

    def set_text(self, text: object) -> None:
        self._text = str(text)
        self._sink.room_field(self._name, self._text)

    def get_text(self) -> str:
        return self._text

    def set_label(self, text: object) -> None:
        self._label = str(text)
        self._sink.room_field(self._name, self._label)

    def get_label(self) -> str:
        return self._label

    def get_selected(self) -> int:
        return 0

    def __getattr__(self, method: str):
        if method.startswith("__"):
            raise AttributeError(method)

        def absorb(*args: Any, **_kwargs: Any) -> None:
            self._sink.widget(self._name, method, args)
        return absorb


class _App:
    """The ``app`` the portal settings path and the updater talk to (no window)."""

    selftest = False

    def __init__(self, host: "HeadlessHost") -> None:
        self._host = host

    def quit(self) -> None:
        self._host.ui.quit_requested()

    def release(self) -> None:
        pass

    def apply_accent(self, value: object) -> None:
        self._host.ui.setting("accent", value)

    def apply_density(self, value: object) -> None:
        self._host.ui.setting("density", value)


class _SinkEffects:
    """Host settings side effects (``portal_host_ops.HostSettingsEffects``) as sink events."""

    def __init__(self, sink: UiSink) -> None:
        self._sink = sink

    def color_scheme(self, value: object) -> None: self._sink.setting("color_scheme", value)
    def auto_theme(self) -> None: self._sink.setting("auto_theme")
    def accent(self, value: object) -> None: self._sink.setting("accent", value)
    def density(self, value: object) -> None: self._sink.setting("density", value)
    def widget(self, key: str, value: object) -> None: self._sink.setting(key, value)
    def saved(self) -> None: self._sink.setting("saved")


def _bind(host: object, controller: object, names: tuple[str, ...]) -> None:
    for name in names:
        setattr(host, name, getattr(controller, name))


# Methods taken from existing controllers. Everything else those controllers own
# (dialogs, rows, shortcuts, menus) is replaced by the sink or intentionally absent.
_QUEUE_METHODS = ("_submit_queue", "_pin_upload_paths", "_release_upload_pins", "clear_queue",
                  "_enqueue", "_remove_queue", "_save_room_checkpoint", "open_paths", "open_recent")
_SELECTION_METHODS = ("set_selection", "_retire_unqueued_preview")
_LIFECYCLE_METHODS = ("_cast_preflight_failed", "_stop_sc_core", "_frame_step",
                      "_finish_delayed_close", "_toggle_loop_all", "_shuffle_queue")
_AV_METHODS = ("_resolve_subs", "_active_subs", "_cached_subs", "_subs_status_text",
               "_apply_audio_track_choice", "_apply_subtitle_track_choice", "_apply_picture_choice",
               "_apply_volume_icon", "_commit_volume", "_reject_volume", "_nudge_volume",
               "_on_mute")


class HeadlessHost(SessionMixin):
    """The attribute contract of ``MainWindow`` with a ``UiSink`` instead of widgets."""

    def __init__(self, *, sink: UiSink | None = None, cfg: dict | None = None) -> None:
        configure_owner_dispatch()
        self.ui: UiSink = sink if sink is not None else RecordingSink()
        self.cfg = config_persistence.load_config() if cfg is None else cfg
        self.app = _App(self)
        self.settings_effects = _SinkEffects(self.ui)
        self._queue_component = queue_component.QueueComponent()
        self._operation_state = operation_state.OperationState()
        self._playback_status = playback_status_state.PlaybackStatusState()
        self._device_catalog = device_catalog_state.DeviceCatalogState()
        self._preview_state = preview_state.PreviewState()
        self._room_service = RoomService(queue_store=room_events.store_for(self))
        self.session = None
        self.media = None
        self.tracker = PositionTracker()
        self.local_playback = local_playback.LocalPlayback()
        self.console_lines: list[str] = []
        self._media_cache: dict = {}
        self._preflight_ok: set = set()
        self._subs_cache: tuple[str, str | None] = ("", None)
        self._dlna_cancel = None
        self._syncing = False
        self._finished_handled = False
        self._closing = False
        self._closing_hold = False
        self._cast_starting = False
        self._timers_enabled = False
        self._observed = False
        self._portal = None
        self._portal_ip: str | None = None
        self.poll_port: Callable[[], bool] | None = None  # slice 7 fills receiver polling
        self._last_state = "IDLE"
        # Engine state the window initialises lazily; the engine compares or reads these
        # before it first writes them, so a host must start them defined.
        self._adopting_session = None
        self._attempt_mode = None
        self._cast_feedback = None
        self._cast_tried: list = []
        self._deferred_seek = None
        self._deferred_seek_attempt = None
        self._deferred_seek_ticks = 0
        self._deferred_seek_timer = None
        self._external_display_clock = None
        self._external_runtime = None
        self._force_transcode_once = False
        self._decoder_ladder = None
        self._last_cast_path = None
        self._playback_attempt = None
        self._recovery_plan = None
        self._remote_url_cast_generation = 0
        self._restart_stop_token = None
        self._restart_token = None
        self._retry_in_flight = False
        self._stop_context = None
        self.update_notice: str | None = None
        self.monitor = None
        self.meter = None
        self.preview = Surface("preview", self.ui)
        # Widgets the engine, portal and queue code read or write; all absorbed.
        for name in ("seekbar", "elapsed_label", "remaining_label", "np_title", "np_meta",
                     "menu_button", "mark_a_button", "mark_b_button", "preview_picture",
                     "local_video", "embedded_dropdown", "state_chip",
                     "portal_status_label", "portal_url_label", "portal_pin_label",
                     "portal_copy_button", "portal_activity_label", "portal_room_name_label"):
            setattr(self, name, Surface(name, self.ui))
        self.np_title.set_text("Ready to cast")
        self.np_meta.set_text("Add media to the queue and cast it")
        # Existing GTK-free controller logic, bound by name (thin adapters).
        cast_portal_queue.PortalQueueController.install(self)
        queue_controller = cast_queue.QueueController(self)
        _bind(self, queue_controller, _QUEUE_METHODS)
        _bind(self, queue_preview.QueuePreviewController(self), _SELECTION_METHODS)
        queue_prewarm_ui.QueuePrewarmController.install(self)
        _bind(self, cast_lifecycle.LifecycleController(self), _LIFECYCLE_METHODS)
        _bind(self, cast_av.AvController(self), _AV_METHODS)
        self._retry = cast_retry_ui.RetryController(self)
        self._retry_action = self._retry.action
        self._upload_recovery = portal_upload_recovery.PortalUploadRecoveryController(
            self, glib=_OwnerGLib)
        self._reconcile_portal_casts = self._upload_recovery.reconcile
        self._retry_portal_cast = self._upload_recovery.retry
        self._portal_ctl = cast_portal.PortalController(self)
        _bind(self, self._portal_ctl, ("_refresh_portal", "_stop_portal",
                                       "_portal_dispatch", "_portal_handle"))
        self._activity_flight = None

    # --- state the window keeps in small GTK-free components -------------------------

    @property
    def queue(self) -> list[str]:
        return self._queue_component.paths

    @queue.setter
    def queue(self, value: list[str]) -> None:
        lock = getattr(getattr(self, "_room_service", None), "_lock", None)
        store = getattr(self, "_queue_store", None)
        if lock is not None:
            with lock:
                self._queue_component.paths = value
                if store is not None:
                    store.sync(value)
            return
        self._queue_component.paths = value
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
    def _stream_watchdog(self):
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

    _preview_path = preview_state.PreviewField("path")
    _preview_position = preview_state.PreviewField("position")
    _preview_generation = preview_state.PreviewField("generation")
    _preview_pending = preview_state.PreviewField("pending")
    _preview_busy = preview_state.PreviewField("busy", bool)
    _preview_timer_id = preview_state.PreviewField("timer_id")
    _preview_sparse = preview_state.PreviewField("sparse", bool)
    _preview_fast = preview_state.PreviewField("fast", bool)
    _preview_inflight_sparse = preview_state.PreviewField("inflight_sparse", bool)
    _preview_head = preview_state.PreviewField("head")
    _preview_shown = preview_state.PreviewField("shown")
    _local_video_path = preview_state.PreviewField("local_video_path")
    _local_start_pending = preview_state.PreviewField("local_start_pending")

    # --- receiver selection (cfg + discovery catalog; polling is slice 7) -------------

    def _device(self) -> str:
        return self.cfg["device"]

    def _dlna_renderer(self, device: str | None = None):
        return self._dlna_by_key.get(device or self._device())

    def _volume_control_available(self) -> bool:
        """Cast always has volume; a DLNA renderer only with RenderingControl."""
        return not self._device().startswith("DLNA · ") or getattr(
            self._dlna_renderer(), "supports_rendering_control", False)

    def _device_host(self, device: str) -> str | None:
        renderer = self._dlna_renderer(device)
        if renderer is not None:
            return renderer.host
        if device in settings.TargetSettings.from_config(self.cfg).cast_targets:
            return device
        return castctl.unique_discovered_host(device, self.devices)

    def _poll_device(self) -> bool:
        port = self.poll_port
        return port() if port is not None else True

    # --- view calls absorbed by the sink ---------------------------------------------

    def _refresh_controls(self) -> None:
        self.ui.refresh_controls()

    def _rebuild_queue(self) -> None:
        """Headless rows: invalidate/prune portal views, checkpoint, tell the sink."""
        for name in ("_portal_invalidate_queue_status", "_portal_prune_queue_provenance"):
            hook = getattr(self, name, None)
            if callable(hook):
                hook()
        selected = (self.queue[self.selected_index]
                    if self.selected_index is not None and 0 <= self.selected_index < len(self.queue)
                    else None)
        self.selected_index = self.queue.index(selected) if selected in self.queue else None
        self.ui.rebuild_queue()
        self._refresh_controls()
        self._save_room_checkpoint()

    def toast(self, message: str, *, error: bool = False, action=None) -> None:
        self.ui.toast(message, error=error)

    def _console(self, text: str) -> None:
        self.console_lines.append(str(text))
        del self.console_lines[:-500]
        import console_log
        console_log.shared().add(text)  # redacted feed behind the web casting console (#3059)
        self.ui.console(str(text))

    def _notify(self, event: str, detail: str = "") -> None:
        self.ui.notify(event, detail)       # desktop notifications are dropped (#2007)

    def _update_details(self, snapshot=None) -> None:
        self.ui.details(snapshot)

    def _update_transport_icon(self) -> None:
        self.ui.transport()

    def _set_now_playing_labels(self, media, session) -> None:
        self.ui.now_playing(title=self.np_title.get_text(), meta=self.np_meta.get_text())

    def _set_levels_hint(self, text: str) -> None:
        self.ui.levels_hint(text)

    def _update_audio_choices(self, media) -> None:
        self.ui.widget("audio_choices", "update", (media,))

    def _update_embedded_choices(self, media) -> None:
        self.ui.widget("embedded_choices", "update", (media,))

    def _refresh_direct_note(self) -> None:
        self.ui.widget("direct_note", "refresh")

    def _apply_color_scheme(self) -> None:
        self.ui.setting("color_scheme", settings.AppearanceSettings.from_config(self.cfg).color_scheme)

    def _build_menu(self):
        return None

    def _remember_normal_geometry(self) -> None:
        pass

    def _add_recent(self, path: str) -> None:
        recents = [p for p in settings.HistorySettings.from_config(self.cfg).recents if p != path]
        recents.insert(0, path)
        self.cfg["recents"] = recents[:8]
        config_persistence.save_config(self.cfg)

    def _note_device_used(self) -> None:
        import cast_targets
        target = settings.TargetSettings.from_config(self.cfg)
        self.cfg["device_last_used"] = cast_targets.record_use(
            dict(target.last_used), target.device, time.time())
        config_persistence.save_config(self.cfg)

    def _record_watch(self, event: str) -> None:
        watch_recorder.WatchRecorder._record_watch(self, event)

    def open_video(self) -> None:
        self.ui.toast("Add media from the web page; there is no file dialog here", error=True)

    # No local preview, meter or monitor in a headless host (no screen, no speakers).
    def _local_stream(self):
        return None

    def _toggle_local_preview(self) -> None: pass
    def _unload_local_video(self) -> None: pass
    def _show_nearest_preview(self, position: float) -> None: pass
    def _queue_preview(self, position: float, *, sparse: bool = False, fast: bool = False) -> None: pass
    def _start_monitor(self, media_path, offset: float, chain) -> None:
        # The web Live pane is the screen and the speakers now (#5042): meter the
        # loaded local media in the background so the room can show a real level
        # instead of a fake one. Best-effort: a failure publishes ``levels: null``.
        import live_levels

        levels = getattr(self, "_live_levels", None)
        if levels is None:
            levels = self._live_levels = live_levels.Levels()
        levels.start(media_path, chain, offset=offset,
                     audio_track_index=self._meter_track_index(),
                     stage=live_levels.compressor_stage(chain))

    def _meter_track_index(self) -> int:
        """The loaded audio track, so the meter measures the sound being sent."""
        state = getattr(getattr(self, "session", None), "state", None)
        index = getattr(state, "audio_track_index", 0)
        return index if type(index) is int and index >= 0 else 0

    def _stop_monitor(self, reset: bool = True) -> None:
        levels = getattr(self, "_live_levels", None)
        if levels is None or not reset:
            # Pause keeps the bounded pass and its windows so play meters again;
            # the status payload rests at the floor while the tracker is paused.
            return
        self._live_levels = None
        levels.stop()
    def _resume_monitor(self) -> None: pass
    def _select_queue_path(self, path: str | None) -> None: pass
    def _refresh_thumbnail_strip(self, *_args, **_kwargs) -> None: pass

    # --- window verbs ----------------------------------------------------------------

    def get_application(self) -> _App:
        return self.app

    def get_mapped(self) -> bool:
        return self._observed

    def present(self, *_args, **_kwargs) -> None:
        pass

    def is_fullscreen(self) -> bool: return False
    def is_maximized(self) -> bool: return False
    def fullscreen(self) -> None: pass
    def unfullscreen(self) -> None: pass
    def maximize(self) -> None: pass
    def unmaximize(self) -> None: pass

    def close(self) -> None:
        self.ui.quit_requested()

    # --- timers and lifecycle --------------------------------------------------------

    def start_timers(self) -> None:
        self._timers_enabled = True
        self._sync_portal_activity_timer()

    def _stop_ui_timers(self) -> None:
        self._timers_enabled = False

    def shutdown(self, *, reason: str = "close",
                 confirm: Callable[[str], bool] = lifecycle_core.deny_confirm) -> bool:
        """The shared ordered exit. A live cast is never stopped unless ``confirm`` agrees
        (or ``reason == "signal"``); returns True when the close is held or refused."""
        ports = lifecycle_core.ShutdownPorts(
            confirm=confirm, save_config=config_persistence.save_config,
            flush_config=config_persistence.flush_config,
            bounce_granted=lifecycle_core.default_bounce_granted,
            bounce_pending=lifecycle_core.default_bounce_pending)
        return lifecycle_core.shutdown(self, ports, reason=reason)

    def _flush_stale_state(self) -> None:
        lifecycle_core.flush_stale_state(self)

    # --- portal host (portal_host_core) ----------------------------------------------

    def _attach_update_runner(self) -> None:
        portal_host_core.attach_update_runner(self)

    def _portal_timing(self):
        return portal_host_core.portal_timing(self)

    def _shutdown_plan(self):
        return portal_host_core.shutdown_plan_for(self)

    def _finish_shutdown(self) -> None:
        portal_host_core.finish_shutdown(self)

    def _stop_house_services(self, *, keep_fingerprint: bool = False) -> None:
        portal_host_core.stop_house_services(self, keep_fingerprint=keep_fingerprint)

    def _ensure_library_indexer(self, folders=None) -> None:
        portal_host_core.ensure_library_indexer(self, folders)

    def _ensure_mesh_library(self, indexer, current) -> None:
        portal_host_core.ensure_mesh_library(self, indexer, current)

    def on_library_folders_changed(self, folders) -> None:
        self._ensure_library_indexer(folders)

    def _portal_revoke_selected(self, selected: int | None = None) -> str:
        outcome = portal_host_core.revoke_selected_guest(self, selected)
        if outcome == "revoked":
            self.toast("Guest access revoked; playback continues")
            self._refresh_portal_activity()
        return outcome

    def _portal_end_guest_access(self) -> None:
        pin = portal_host_core.end_guest_access(self)
        if pin is None:
            return
        self.portal_pin_label.set_text(pin)
        self._refresh_portal_activity()
        self.toast("Everyone signed out. New room PIN ready; playback continues.")

    def _portal_toggle_lock(self) -> None:
        server = getattr(getattr(self, "_portal", None), "server", None)
        if server is None:
            self.toast("The shared room is not running", error=True)
            return

        def done(locked):
            self.ui.room_lock(locked)
            self.toast("Room locked: new guests are refused" if locked
                       else "Room unlocked: new guests can join")

        def failed(_message=None):
            self.toast("Could not change the room lock. Try again.", error=True)

        if not portal_host_core.toggle_room_lock(server, done, failed):
            failed()

    def _refresh_portal_activity(self) -> bool:
        """Collect room activity off the owner loop and apply it through the sink."""
        if self._closing:
            self._portal_activity_timer = None
            return False
        if self._activity_flight is not None:
            return True
        portal = self._portal
        if portal is None:
            self._apply_portal_activity(([], {}, [], [], False))
            return True
        token = object()
        self._activity_flight = token

        def clear(_message=None):
            if self._activity_flight is token:
                self._activity_flight = None

        def done(result):
            if self._activity_flight is not token:
                return
            clear()
            if not self._closing and self._portal is portal:
                self._apply_portal_activity(result)

        if not Async.run(lambda: portal_host_core.collect_activity(portal),
                         done=done, failed=clear, domain="background"):
            clear()
        return True

    def _apply_portal_activity(self, result) -> None:
        if self._closing:
            return
        view = portal_host_core.activity_view(result)
        roster = portal_host_core.guest_roster(view.participants)
        self.portal_guest_ids = roster.ids
        self.portal_guest_online_names = roster.online_names
        self.ui.guests(roster.roster, roster.ids)
        self.portal_activity_label.set_text(view.text)
        self.ui.peer_links(view.peers, available=view.available)
        portal_host_core.apply_activity_effects(self, view)
        self.ui.mesh_refresh()
        cast_mesh.push_clients(self, people=view.participants, screens=view.screens)

    # --- portal room (portal_room_core) ----------------------------------------------

    def reload_house_services(self) -> None:
        portal_room_core.reload_house_services(self)

    def _sync_portal_activity_timer(self) -> None:
        if self._closing or self._portal is None or not self._timers_enabled:
            return
        period = portal_room_core.activity_period_ms(self.get_mapped())
        current = getattr(self, "_portal_activity_timer", None)
        if current is not None and period == getattr(self, "_portal_activity_period", None):
            return
        if current is not None:
            owner_loop.source_remove(current)
        self._portal_activity_period = period
        self._portal_activity_timer = owner_loop.timeout_add(period, self._refresh_portal_activity)

    def _portal_apply_music_autogain(self, value: bool) -> str:
        return portal_room_core.apply_music_autogain(self, value)

    def _portal_apply_command(self, envelope):
        return portal_room_core.apply_command(self, envelope)

    def _rename_portal_room(self, value: object) -> None:
        portal_room_core.rename_room(self, value)

    def _publish_portal_status(self) -> None:
        from portal_room import clean_room_name
        name = clean_room_name(settings.RoomSettings.from_config(self.cfg).name)
        if self.portal_room_name_label.get_text() != name:
            self.portal_room_name_label.set_text(name)
        portal_room_core.publish_status(self)

    def _portal_upload_target(self) -> dict:
        return portal_room_core.upload_target(self)

    def _set_room_join_link(self, url: str | None, note: str | None = None) -> None:
        self.ui.room_link(url, note)

    def _show_portal_qr(self, url: str | None) -> None:
        # The portal serves the QR image at /join-qr.png; the sink only learns the URL.
        self.ui.room_link(url)

    def _refresh_portal_qr(self) -> None:
        current = self._portal
        if current is None:
            return
        url = current.join_url()
        if url == getattr(self, "_portal_qr_url", None):
            return
        self._portal_qr_url = url
        self.portal_url_label.set_text(url)
        self._set_room_join_link(url)


class _OwnerGLib:
    """The slice of GLib that the upload-recovery controller uses, on the owner loop."""

    timeout_add = staticmethod(owner_loop.timeout_add)
    idle_add = staticmethod(owner_loop.idle_add)
    source_remove = staticmethod(owner_loop.source_remove)
