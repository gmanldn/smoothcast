"""Receiver discovery, status polling and selection for the main window."""
from __future__ import annotations
from gi_lazy import Gtk  # desktop-only namespace, loaded on first use
import owner_loop  # the state owner's timers (#2007)
import task_runtime
import math
import time
import castctl
import state_labels
import dlna
import playback_state
import cast_targets
import reliability_metrics
import errors
import command_trace
from async_jobs import UserFacingError
from castctl import fmt_time
from config_persistence import save_config
from settings import TargetSettings
from ui_async import Async


class DeviceDiscoveryController:
    """Composition replacement for DeviceDiscoveryMixin (#691); all state stays on the window."""

    def __init__(self, window) -> None:
        self.w = window

    def scan_devices(self) -> None:
        w = self.w
        if w.scan_busy:
            # Queue one refresh, rather than publishing the older in-flight
            # result or launching unbounded simultaneous SSDP scans.
            w._scan_again = True
            return
        w._scan_again = False
        w.scan_busy = True
        w.device_detail.set_text("Scanning Cast and DLNA receivers…")

        def work():
            failures = []
            # These are independent network protocols. Start both while this
            # bounded discovery worker is active, then merge only their
            # results here; GTK state remains owned by the completion callback.
            runtime = task_runtime.shared()
            scope = runtime.scope(deadline=31.0)

            def guarded(scan):
                try:
                    return scan(), None
                except Exception as exc:  # noqa: BLE001 - isolate one protocol failure
                    return None, exc

            try:
                cast_future = runtime.submit("network", scope, lambda _scope: guarded(castctl.scan))
                dlna_future = runtime.submit("network", scope, lambda _scope: guarded(dlna.discover))
                for label, future in (("Cast", cast_future), ("DLNA", dlna_future)):
                    try:
                        if future is None:
                            raise RuntimeError("discovery runtime is unavailable")
                        devices, error = future.result(timeout=31.0)
                        if error is not None:
                            raise error
                    except Exception as exc:  # noqa: BLE001 - boundary: other protocol continues
                        devices = None
                        failures.append(f"{label} discovery: {exc}")
                        errors.record("discovery.failed", {"protocol": label.lower()})
                    if label == "Cast":
                        cast_devices = devices
                    else:
                        dlna_devices = devices
            finally:
                scope.cancel()
            if cast_devices is None and dlna_devices is None:
                spec = errors.CATALOGUE["discovery.failed"]
                raise UserFacingError(
                    spec.message, detail="; ".join(failures), code=spec.code,
                )
            return cast_devices, dlna_devices

        def completed(devices):
            if w._closing:
                w.scan_busy = False
                return
            if w._scan_again:
                w.scan_busy = False
                # Publish the completed snapshot before servicing the queued
                # refresh, so a discovered receiver is never hidden behind
                # successive scan requests.
                w._scan_done(devices)
                w.scan_devices()
                return
            w._scan_done(devices)

        def failed(message):
            if w._closing:
                w.scan_busy = False
                return
            if w._scan_again:
                w.scan_busy = False
                w.scan_devices()
                return
            w._scan_failed(message)

        Async.run(work, done=completed, failed=failed, domain="discovery")

    def _initial_scan(self) -> bool:
        w = self.w
        w.scan_devices()
        return False

    def _scan_done(self, devices) -> None:
        w = self.w
        w.scan_busy = False
        cast_fresh = dlna_fresh = True
        if isinstance(devices, tuple):
            cast_devices, discovered_dlna = devices
            cast_fresh = cast_devices is not None
            dlna_fresh = discovered_dlna is not None
            if cast_devices is None:
                cast_devices = w.devices
            if discovered_dlna is not None:
                w.dlna_devices = discovered_dlna
        else:
            cast_devices = devices
        w.devices = cast_devices
        w._dlna_by_key = {renderer.key: renderer for renderer in w.dlna_devices}
        saved_uuid = TargetSettings.from_config(w.cfg).device_uuid
        unlocked = not (w.session is not None or w.busy
                        or w._cast_starting or w.external)
        if unlocked and saved_uuid and cast_fresh:
            matched = castctl.uniquely_named_device(saved_uuid, cast_devices)
            if matched is not None and matched.name != w.cfg["device"]:
                # Pending volume write targets the old receiver.
                if w._volume_job is not None:
                    owner_loop.source_remove(w._volume_job)
                    w._volume_job = None
                w._volume_target = None
                w.cfg["device"] = matched.name
                save_config(w.cfg)
                w.toast(f"Reconnected renamed Cast receiver: {matched.name}")
                w._poll_device()
        target_settings = TargetSettings.from_config(w.cfg)
        names = cast_targets.ordered_names(
            [d.name for d in cast_devices] + list(w._dlna_by_key),
            list(target_settings.cast_targets),
            list(target_settings.favourites),
            dict(target_settings.last_used),
        )
        selected_index = cast_targets.select_index(names, w.cfg["device"])
        model = w.device_dropdown.get_model()
        same_names = (model is not None and model.get_n_items() == len(names)
                      and all(model.get_string(i) == name for i, name in enumerate(names)))
        if not same_names or w.device_dropdown.get_selected() != selected_index:
            w._syncing = True
            try:
                if not same_names:
                    w.device_dropdown.set_model(Gtk.StringList.new(names))
                if w.device_dropdown.get_selected() != selected_index:
                    w.device_dropdown.set_selected(selected_index)
            finally:
                w._syncing = False
        selected_device = next((d for d in cast_devices if d.name == w.cfg["device"]), None)
        # Migrate older configurations when the selected display name itself
        # is unique. Do not adopt a duplicate name or overwrite a saved UUID.
        if cast_fresh and not saved_uuid and selected_device is not None and selected_device.uuid:
            selected_uuid = selected_device.uuid
            unique = castctl.uniquely_named_device(selected_uuid, cast_devices)
            if unique is selected_device and selected_uuid:
                w.cfg["device_uuid"] = selected_uuid
                save_config(w.cfg)
        dlna_selected = w._dlna_renderer()
        if ((w._device().startswith("DLNA · ") and not dlna_fresh)
                or (not w._device().startswith("DLNA · ") and not cast_fresh)):
            w.device_detail.set_text("Discovery incomplete — checking the selected receiver")
            w._set_device_badge("CHECKING")
        elif dlna_selected is not None:
            w.device_detail.set_text(
                f"DLNA/UPnP · {dlna_selected.model or 'MediaRenderer'} · {dlna_selected.host}"
            )
            w._set_device_badge("DLNA FOUND")
        elif selected_device is not None:
            w.device_detail.set_text(
                f"{selected_device.model or 'Google Cast receiver'} · {selected_device.manufacturer or 'Unknown maker'} · {selected_device.host}"
            )
            w._set_device_badge("FOUND ON LAN")
        elif w.cfg["device"] in TargetSettings.from_config(w.cfg).cast_targets:
            w.device_detail.set_text(
                f"Manual Google Cast target {w.cfg['device']} · checking connectivity"
            )
            w._set_device_badge("MANUAL IP")
        else:
            w.device_detail.set_text(
                "Selected Cast receiver not found. Choose another receiver or add its IP."
                if cast_devices or w.dlna_devices else "No Cast or DLNA receivers discovered. Check Wi-Fi/VPN or firewall."
            )
            w._set_device_badge("NOT FOUND", "offline")
        if w._device() and w.device_state in {"OFFLINE", "UNKNOWN"}:
            w._poll_device()
        if hasattr(w, "_refresh_network_activity"):
            w._refresh_network_activity()

    def _scan_failed(self, message) -> None:
        w = self.w
        w.scan_busy = False
        # A failed scan is not a successful empty scan. Retain the last known
        # targets and let the independent status query determine reachability.
        w.device_detail.set_text("Scan failed — last known targets retained; check Wi-Fi or VPN")
        w._set_device_badge("SCAN FAILED", "offline")
        w.toast(str(message), error=True)

    def _poll_device(self) -> bool:
        w = self.w
        device = w._device()
        renderer = w._dlna_renderer(device)
        if castctl.watch_status(w, device, renderer is None,
                                owner_loop.idle_add, w._poll_done):
            return True
        if w.poll_busy:
            return True
        if device.startswith("DLNA · ") and renderer is None:
            # A missing DLNA discovery record must never be sent to catt.
            w._poll_done(None)
            return True
        w.poll_busy = True
        poll_started = time.monotonic()

        def completed(info):
            # A read already in flight when Stop/Play/Pause began is stale,
            # even when the selected receiver name has not changed.
            if command_trace.receiver_mutation_after(device, poll_started):
                w.poll_busy = False
                return
            # A late response belongs only to the receiver it queried.
            if device != w._device():
                w.poll_busy = False
                w._poll_device()
                return
            w._poll_done(info)

        def failed(message):
            if device != w._device():
                w.poll_busy = False
                w._poll_device()
                return
            w._poll_failed(message)

        Async.run(
            (lambda: dlna.info(renderer)) if renderer else (lambda: castctl.info(device)),
            done=completed, failed=failed, domain="status",
        )
        return True

    def _poll_done(self, info) -> None:
        w = self.w
        w.poll_busy = False
        # A busy receiver often misses one status read; keep the last good
        # reading for two misses instead of flashing the device "Offline".
        if info is None and w.device_info is not None and getattr(w, "_poll_misses", 0) < 2:
            w._poll_misses = getattr(w, "_poll_misses", 0) + 1
            return
        w._poll_misses = 0
        if info is not None:
            w._receiver_seen_at = time.monotonic()  # age of device_info, for the stall watchdog
        self._observe_room_status(info)
        previous = w.device_state
        w.device_info = info
        w.device_state = castctl.player_state(info)
        if info is None:
            w.device_state = "OFFLINE"
        w._set_device_badge(
            state_labels.present(w.device_state).short.upper(),
            "offline" if w.device_state == "OFFLINE" else "online",
        )
        reliability_metrics.observe(w, w.device_state)
        self._update_owned_clock(info)
        try:
            reliability_metrics.confirm_seek(w, w.device_state, info)
        except Exception:
            pass
        volume = castctl.volume_percent(info)
        if volume is not None and time.monotonic() - w._volume_user_ts > 3:
            w._syncing = True
            w.volume_scale.set_value(volume)
            w._syncing = False
        if info is not None:
            muted = castctl.volume_muted(info)
            w._syncing = True
            w.mute_button.set_active(muted)
            w._syncing = False
            w._apply_volume_icon()
        w._detect_external()
        if w.external and info:
            title, _size = playback_state.external_media_labels(info)
            details = playback_state.external_details(
                info, length_label=getattr(w, "_external_duration_label", None))
            if w.np_title.get_text() != title:
                w.np_title.set_text(title)
            if details and w.np_meta.get_text() != details:
                w.np_meta.set_text(details)
        if w.session is None and w._url_cast_url is not None:
            if playback_state.url_cast_matches(info, w._url_cast_url):
                w._url_cast_seen = True
            elif w._url_cast_seen:
                # A different active content replaced our URL cast; never stop
                # that replacement when the sleep timer expires.
                w._url_cast_url = None
                w._url_cast_seen = False
        if playback_state.playback_ended(
            previous, w.device_state,
            has_session=w.session is not None, busy=w.busy,
        ):
            w._maybe_finished()
        w._join_slate_observe(info)
        w._refresh_controls()
        w._update_header_subtitle()

    def _update_owned_clock(self, info) -> None:
        """Track the source timeline, not the receiver's encoded presentation."""
        w = self.w
        # BUFFERING does not establish that source time is advancing.
        w.tracker.set_state(w.device_state == "PLAYING")
        if not w.session or not info:
            return
        state = w.session.state
        if state is None:
            return
        # A verified local session already carries its probed source runtime.
        # A receiver can omit duration, mark finite HLS LIVE, or report only
        # the remaining presentation length after a seek.
        try:
            source_duration = float(state.duration)
        except (TypeError, ValueError, OverflowError):
            source_duration = 0.0
        if math.isfinite(source_duration) and source_duration > 0:
            w.tracker.duration = source_duration
        else:
            source_duration = None
        current_time = info.get("current_time")
        if current_time is None or isinstance(current_time, bool):
            return  # do not invent a position when the receiver has none
        try:
            device_time = float(current_time)
            if not math.isfinite(device_time) or device_time < 0:
                return
            if w.session.mode == "transcode":
                absolute = playback_state.absolute_encoded_position(
                    state.offset, device_time, source_duration or 0.0,
                    speed=state.speed,
                )
                if absolute is not None:
                    w.tracker.device_update(absolute, source_duration, rate=state.speed)
            else:
                reported = info.get("duration")
                if source_duration is None and reported is not None:
                    try:
                        source_duration = float(reported)
                    except (TypeError, ValueError, OverflowError):
                        source_duration = None
                w.tracker.device_update(device_time, source_duration, rate=1.0)
        except (TypeError, ValueError, OverflowError):
            pass

    def _poll_failed(self, message) -> None:
        w = self.w
        w.poll_busy = False
        w.device_info = None
        w.device_state = "OFFLINE"
        self._observe_room_status(None)
        clock = getattr(w, "_external_display_clock", None)
        if clock is not None:
            clock.set_state(False)
        w._set_device_badge("OFFLINE", "offline")
        w._refresh_controls()
        w._console(f"Device status unavailable: {message}")

    def _observe_room_status(self, info) -> None:
        w = self.w
        room = getattr(w, "_room_service", None)
        if room is not None:
            room.observe_receiver_status(w._device(), info)

    def _add_cast_target(self) -> None:
        """Manually connect to a Google Cast receiver when mDNS is blocked."""
        w = self.w
        # Return and Add IP reach this handler even when a widget is disabled
        # (for instance, a pending signal). Never retarget an owned TV.
        if (w.session is not None or w.busy
                or w._cast_starting or w.external):
            w.toast("Stop this cast before switching receivers.", error=True)
            return
        try:
            target = castctl.validate_manual_target(w.cast_ip_entry.get_text())
        except ValueError:
            w.toast("Enter a valid private IPv4 address for a Google Cast receiver.", error=True)
            return
        targets = w.cfg.get("cast_targets")
        if not isinstance(targets, list):
            targets = []
        if target not in targets:
            targets.append(target)
        w.cfg["cast_targets"] = targets[-32:]
        w.cfg["device"] = target
        w.cfg["device_uuid"] = ""  # Manual IP does not claim a discovered identity.
        save_config(w.cfg)
        w.cast_ip_entry.set_text("")
        w._scan_done(w.devices)
        w.toast(f"Added Google Cast target {target}; checking receiver")
        w._poll_device()

    def _on_device_selected(self, dropdown, _param) -> None:
        w = self.w
        if w._syncing:
            return
        index = dropdown.get_selected()
        model = dropdown.get_model()
        if index == Gtk.INVALID_LIST_POSITION or model is None:
            return
        name = model.get_string(index)
        if name == cast_targets.CHOOSE_RECEIVER:
            return
        if (name and name != w.cfg["device"]
                and (w.session is not None or w.busy
                     or w._cast_starting or w.external)):
            # Keep A selected even if a queued GTK signal tries to select B.
            # Commands already in flight must retain their receiver identity.
            w._syncing = True
            try:
                for current_index in range(model.get_n_items()):
                    if model.get_string(current_index) == w.cfg["device"]:
                        dropdown.set_selected(current_index)
                        break
            finally:
                w._syncing = False
            w.toast("Stop this cast before switching receivers.", error=True)
            return
        if name and name != w.cfg["device"]:
            # Never allow a previously queued volume write for A to affect B.
            if w._volume_job is not None:
                owner_loop.source_remove(w._volume_job)
                w._volume_job = None
            w._volume_target = None
            w.cfg["device"] = name
            matches = [d for d in w.devices if d.name == name and d.uuid]
            uuid = ""
            if len(matches) == 1 and name not in w._dlna_by_key and name not in TargetSettings.from_config(w.cfg).cast_targets:
                candidate = matches[0]
                candidate_uuid = getattr(candidate, "uuid", "")
                if candidate_uuid and castctl.uniquely_named_device(candidate_uuid, w.devices) is candidate:
                    uuid = candidate_uuid
            w.cfg["device_uuid"] = uuid
            save_config(w.cfg)
            w.title_widget.set_subtitle(name)
            w.toast(f"Now controlling {name}")
            w._set_device_badge("CONNECTING")
            w._poll_device()

    def _detect_external(self) -> None:
        import external_duration_observation as observation

        w = self.w
        info = w.device_info
        idle = (w.device_state in {"OFFLINE", "IDLE", "UNKNOWN"}
                or w._join_slate_showing(info))  # our own idle slate is not user playback (#420)
        if idle:
            observation.reset_window(w)
            w._external_runtime = None
            w._external_display_clock = None
            if w.external:
                w.external = False
            # An idle receiver must not leave an old URL cast marked as owned.
            w._url_cast_url = None
            w._url_cast_seen = False
            if not w.session:
                w.now_playing = None
                w.tracker.clear()
            return
        state = w.session.state if w.session is not None else None
        stop_context = getattr(w, "_stop_context", None)
        if (w.session is None and stop_context is not None
                and stop_context[0] is getattr(w, "_playback_attempt", None)):
            state = stop_context[1]
        if state is not None:
            if (state.mode == "transcode" and
                    playback_state.hls_session_matches(
                        info, state.stream_url, state.title,
                    )):
                observation.reset_window(w)
                w.external = False  # Exact saved HLS URL; encoder may be done.
                return
            if (state.mode == "direct" and playback_state.direct_owned_matches(
                    info, state.title, getattr(state, "direct_content_id", ""))):
                observation.reset_window(w)
                w.external = False
                return
            if (state.mode not in {"transcode", "direct"}
                    and w.session is not None and w.session.active()):
                observation.reset_window(w)
                w.external = False
                return
        # A matching port, title or playlist suffix is NOT ownership proof.
        # Without a matching saved stream the receiver is playing other media.
        # Invalidate any queued recovery restart before it can reclaim the
        # receiver. This token is separate from a deliberate new cast attempt.
        if getattr(w, "_restart_token", None) is not None:
            w._restart_token = None
        if not getattr(w, "_cast_starting", False):
            w._playback_attempt = object()
        w.external = True
        w.tracker.clear()
        w._external_runtime = None
        metadata, generation = observation.observe_window(w, info, submit=Async.run)
        clock = playback_state.external_display_clock(info, w.device_state, metadata,
                                                      generation=generation)
        total, provenance = playback_state.external_display_duration(info, metadata,
                                                                     generation=generation)
        w._external_duration_label = observation.label(info, total, provenance)
        w._external_display_clock = clock
        # Paint the first receiver sample immediately, including paused media.
        # The separate display clock never makes the external stream seekable.
        if hasattr(w, "np_title"):
            title, size = playback_state.external_media_labels(info)
            w.np_title.set_text(title)
            w.np_title.set_tooltip_text(title)
            length = w._external_duration_label
            w.np_meta.set_text(f"{size} · Length: {length} · External stream")
        if hasattr(w, "seekbar"):
            position = clock.value()
            w.seekbar.set_state(position, clock.duration, None, unknown_length=position is not None)
            if not getattr(w.seekbar, "scrubbing", False):
                w.elapsed_label.set_text(fmt_time(position))
                w.remaining_label.set_text(w._external_duration_label)

    def _device(self) -> str:
        w = self.w
        return w.cfg["device"]

    def _dlna_renderer(self, device: str | None = None) -> dlna.Renderer | None:
        w = self.w
        return w._dlna_by_key.get(device or w._device())

    def _volume_control_available(self) -> bool:
        w = self.w
        return not w._device().startswith("DLNA · ") or getattr(
            w._dlna_renderer(), "supports_rendering_control", False
        )

    def _device_host(self, device: str) -> str | None:
        w = self.w
        renderer = w._dlna_renderer(device)
        if renderer is not None:
            return renderer.host
        if device in TargetSettings.from_config(w.cfg).cast_targets:
            return device
        return castctl.unique_discovered_host(device, w.devices)

    @classmethod
    def install(cls, window) -> "DeviceDiscoveryController":
        """Bind every method onto ``window`` and return the controller."""
        controller = cls(window)
        for name in DEVICE_DISCOVERY_CONTROLLER_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


DEVICE_DISCOVERY_CONTROLLER_METHODS = ('scan_devices', '_initial_scan', '_scan_done', '_scan_failed', '_poll_device', '_poll_done', '_poll_failed', '_add_cast_target', '_on_device_selected', '_detect_external', '_device', '_dlna_renderer', '_volume_control_available', '_device_host')
