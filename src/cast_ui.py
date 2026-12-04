#!/usr/bin/env python3
"""MainWindow UI construction, theming and status text."""
from __future__ import annotations

from gi_lazy import Adw, Gdk, Gio, GLib, Gtk, Pango  # desktop-only, loaded on first use (#961)
import pathlib
import time

from utils import pretty_title
import queue_metadata
import cast_targets

import responsive_layout
import queue_accessibility
import slider_accessibility
import action_state

import async_jobs
import buffer_health
import stream_health
import stream_health_view
import server as hls_server
import notifications
import state_labels
import playback_state
import progress_model

import ui_theme
import ui_tokens
from settings import AppearanceSettings, AudioSettings, RoomSettings, TargetSettings

import version

# GTK-free sources of the cast_widgets names; the drawing widgets themselves
# are imported where they are built, so this module imports without PyGObject.
from castctl import fmt_time
from config_persistence import refresh_config, save_config
from smoothcast_assets import APP_NAME
from ui_async import Async
import network_route_ui
from bookmark_ui import BookmarkUiMixin
from panel_ui import PANEL_TABS, PanelMixin


class UiMixin(PanelMixin, BookmarkUiMixin):

    def _refresh_config_on_focus(self, *_args) -> None:
        """Pick up other instances' settings without replacing local edits."""
        self._sync_ui_timers()
        if not self.is_active():
            return
        # A source checkout can change while this process still runs the old
        # imported modules. Explain that on focus; never hot-swap loaded code.
        self.app._show_stale_runtime_notice(self)
        if not refresh_config(self.cfg):
            return
        appearance = AppearanceSettings.from_config(self.cfg)
        self.app.apply_accent(appearance.accent)
        self.app.apply_density(appearance.density)
        self._apply_color_scheme()
        scheme_action = getattr(self.app, "scheme_action", None)
        if scheme_action is not None:
            scheme_action.set_state(GLib.Variant("s", appearance.color_scheme))
        self._refresh_direct_note()
        self._sync_settings_card_from_config()
        preferences = getattr(self, "_preferences_window", None)
        if preferences is not None:
            preferences.sync_from_owner()
        menu = getattr(self, "menu_button", None)
        if menu is not None:
            menu.set_menu_model(self._build_menu())

    def _sync_settings_card_from_config(self) -> None:
        """Update visible inline controls after another process saves settings."""
        self._syncing = True
        try:
            choices = (
                ("quality_dropdown", "quality", {"high": 0, "balanced": 1, "saver": 2}),
                ("audio_dropdown", "audio", {"original": 0, "dialogue": 1, "night": 2}),
                ("loudness_dropdown", "audio_loudness", {"off": 0, "programme": 1, "album": 2}),
                ("rotation_dropdown", "rotation", {0: 0, 90: 1, 180: 2, 270: 3}),
                ("subs_dropdown", "subs", {"off": 0, "auto": 1, "pick": 2, "embedded": 3}),
            )
            for name, key, indexes in choices:
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.set_selected(indexes.get(self.cfg.get(key), 0))
            for name, key in (
                ("music_autogain_switch", "music_autogain"),
                ("burn_switch", "burn_subs"), ("direct_switch", "direct"),
                ("keep_switch", "keep_streaming"),
            ):
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.set_active(bool(self.cfg.get(key, False)))
            gain = getattr(self, "gain_spin", None)
            if gain is not None:
                gain.set_value(AudioSettings.from_config(self.cfg).gain)
        finally:
            self._syncing = False


    def present(self, minimised: bool = False) -> None:
        """An ordinary launch ends with a visible, focused window.

        GTK's own present() raises and focuses, but a minimised window stays
        minimised on some sessions, so clear that first. ``minimised`` (#2100,
        automated relaunch) maps it minimised without raising or focusing.
        """
        if minimised:
            self.minimize()
            self.set_visible(True)
            return
        self.unminimize()
        super().present()


    def action_report_problem(self) -> None:
        """Open a prefilled GitHub bug form in the browser; nothing is sent by the app (#274)."""
        import issue_report

        try:
            Gio.AppInfo.launch_default_for_uri(issue_report.report_url(version.label()), None)
        except GLib.Error:
            self.toast("Could not open your browser. Copy the report link and open it manually.", error=True)
            return
        self.toast("Opening GitHub. Attach the file from Save diagnostics… to your report.")


    def action_preferences(self) -> None:
        """Reuse one searchable preferences window, keeping the player clean."""
        from preferences_ui import PreferencesWindow

        preferences = getattr(self, "_preferences_window", None)
        if preferences is None:
            preferences = PreferencesWindow(self)
            preferences.connect("close-request", self._preferences_closed)
            self._preferences_window = preferences
        preferences.sync_from_owner()
        preferences.present()

    def _preferences_closed(self, _window) -> bool:
        self._preferences_window = None
        return False


    def _build_menu(self) -> Gio.Menu:
        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Open video…", "app.open")
        section.append("Play locally", "app.play-locally")
        section.append("Add videos to queue…", "app.add-files")
        section.append("Find in the house…", "app.find-house")
        section.append("Add from YouTube…", "app.add-youtube")
        section.append("Open URL…", "app.open-url")
        recents = Gio.Menu()
        for index, path in enumerate(self.cfg["recents"][:8]):
            recents.append(pathlib.Path(path).name, f"app.recent-{index}")
        if self.cfg["recents"]:
            recents.append("Clear recent files", "app.clear-recents")
            section.append_submenu("Open recent", recents)
        favourites = Gio.Menu()
        pinned = RoomSettings.from_config(self.cfg).media_favourites
        for index, path in enumerate(pinned):
            favourites.append(pathlib.Path(path).name, f"app.favourite-{index}")
        favourites.append("Pin or unpin current file", "app.favourite")
        if pinned:
            favourites.append("Clear favourites", "app.clear-favourites")
        section.append_submenu("Favourites", favourites)
        section.append_submenu("Bookmarks", self._build_bookmarks_menu())
        chapter_media = self._chapter_media()
        if chapter_media is not None and chapter_media.chapters:
            section.append_submenu("Chapters", self._build_chapters_menu())
        menu.append_section(None, section)
        playback = Gio.Menu()
        playback.append("Stop stream", "app.stop-stream")
        playback.append("Toggle fullscreen", "app.fullscreen")
        playback.append("Loop", "app.loop")
        playback.append("Pin or unpin receiver", "app.pin-receiver")
        playback.append("Clear watch history", "app.clear-history")
        playlist = Gio.Menu()
        playlist.append("Loop all", "app.loop-all")
        playlist.append("Shuffle queue", "app.shuffle-queue")
        playlist.append("Save playlist", "app.save-playlist")
        playlist.append("Load playlist", "app.load-playlist")
        playback.append("Theater mode", "app.theater")
        playlist.append("Auto-shutdown after playlist", "app.auto-shutdown")
        speed = Gio.Menu()
        for s in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            speed.append(f"{s}x", f"app.speed-{str(s).replace('.','_')}")
        speed.append("Custom…", "app.custom-speed")
        playback.append_submenu("Speed", speed)
        captions = Gio.Menu()
        captions.append("Earlier by 100 ms (G)", "app.subtitle-earlier")
        captions.append("Later by 100 ms (H)", "app.subtitle-later")
        captions.append("Reset delay", "app.subtitle-reset")
        playback.append_submenu("Subtitle delay", captions)
        lipsync = Gio.Menu()
        lipsync.append("Sound earlier by 50 ms (Shift+G)", "app.audio-earlier")
        lipsync.append("Sound later by 50 ms (Shift+H)", "app.audio-later")
        lipsync.append("Reset delay", "app.audio-reset")
        playback.append_submenu("Audio delay (lip-sync)", lipsync)
        sleep = Gio.Menu()
        for m in (0, 15, 30, 45, 60):
            sleep.append(f"{m} min" if m else "Off", f"app.sleep-{m}")
        playback.append_submenu("Sleep timer", sleep)
        playback.append("Screenshot", "app.screenshot")
        menu.append_submenu("Playback", playback)
        menu.append_submenu("Playlist", playlist)
        scheme = Gio.Menu()
        for label, value in (("Follow system", "default"), ("Light", "force-light"), ("Dark", "prefer-dark")):
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("app.color-scheme", GLib.Variant("s", value))
            scheme.append_item(item)
        scheme.append("Auto theme by time", "app.auto-theme")
        menu.append_submenu("Appearance", scheme)
        menu.append("Preferences…", "app.preferences")
        help_menu = Gio.Menu()
        help_menu.append("Benchmark playback quality…", "app.benchmark")
        help_menu.append("Keyboard shortcuts", "app.shortcuts")
        help_menu.append("Save diagnostics…", "app.save-diagnostics")
        help_menu.append("Report a problem…", "app.report-problem")
        help_menu.append("About SmoothCast", "app.about")

        menu.append_submenu("Help", help_menu)
        menu.append("Quit", "app.quit")
        return menu


    def _build_now_playing(self) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body = card
        card.add_css_class("card")
        card.add_css_class("hero-card")
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        eyebrow = Gtk.Label(label=ui_tokens.ROOM_GLANCE_LABELS["now_playing"].upper(),
                            xalign=0.0, hexpand=True)
        eyebrow.add_css_class("eyebrow")
        self.state_chip = Gtk.Label(label="Ready")
        self.state_chip.add_css_class("chip")
        self.state_chip.add_css_class("idle")
        top_row.append(eyebrow)
        top_row.append(self.state_chip)
        body.append(top_row)
        self.np_title = Gtk.Label(label="Ready to cast", xalign=0.0, hexpand=True, ellipsize=3)
        self.np_title.add_css_class("hero-title")
        body.append(self.np_title)
        self.recovery_banner = Gtk.Label(xalign=0.0, wrap=True, visible=False)
        self.recovery_banner.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.recovery_banner.set_accessible_role(Gtk.AccessibleRole.STATUS)
        body.append(self.recovery_banner)
        self.np_meta = Gtk.Label(label="Open a video and send it to your TV", xalign=0.0, wrap=True)
        self.np_meta.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.np_meta.set_max_width_chars(72)
        self.np_meta.add_css_class("dim-label")
        self.np_meta.add_css_class("hero-subtitle")
        body.append(self.np_meta)
        room_glance = Gtk.FlowBox()
        room_glance.set_selection_mode(Gtk.SelectionMode.NONE)
        room_glance.set_homogeneous(True)
        room_glance.set_min_children_per_line(1)
        room_glance.set_max_children_per_line(3)
        room_glance.set_column_spacing(ui_tokens.SPACING["sm"])
        room_glance.set_row_spacing(ui_tokens.SPACING["sm"])
        room_glance.add_css_class("room-glance-grid")
        self.room_glance_values = {}
        for field in ui_tokens.ROOM_GLANCE_FIELDS:
            if field["gtk_slot"] != "summary":
                continue
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                           spacing=ui_tokens.SPACING["xs"])
            tile.add_css_class("room-glance-tile")
            tile.set_hexpand(True)
            caption = Gtk.Label(label=field["label"], xalign=0.0)
            caption.add_css_class("room-glance-label")
            value = Gtk.Label(label=field["gtk_initial"], xalign=0.0, wrap=True)
            value.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            value.add_css_class("room-glance-value")
            tile.append(caption)
            tile.append(value)
            room_glance.append(tile)
            self.room_glance_values[field["key"]] = value
        body.append(room_glance)
        # Preview screen above the scrubbing bar.
        from cast_widgets import PreviewScreen

        self.preview = PreviewScreen()
        self.preview_picture = Gtk.Picture()
        self.preview_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.preview_picture.set_can_target(False)
        self.preview_picture.set_visible(False)
        self.preview_overlay = Gtk.Overlay()
        self.preview_overlay.add_css_class("preview-frame")
        self.preview_overlay.set_overflow(Gtk.Overflow.HIDDEN)
        self.preview_overlay.set_child(self.preview)
        self.preview_overlay.add_overlay(self.preview_picture)
        # Real video/audio playback is embedded into the existing preview panel.
        self.local_video = Gtk.Video()
        self.local_video.set_autoplay(False)
        self.local_video.set_can_target(False)
        self.local_video.set_visible(False)
        self.local_video.set_hexpand(True)
        self.local_video.set_vexpand(True)
        self.preview_overlay.add_overlay(self.local_video)
        subtitle_drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        subtitle_drop.connect("drop", self._drop_subtitle)
        self.preview_overlay.add_controller(subtitle_drop)
        body.append(self.preview_overlay)
        # One row: elapsed, scrubbing bar, time remaining.
        clock_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.elapsed_label = Gtk.Label(label="0:00:00", xalign=0.0, ellipsize=Pango.EllipsizeMode.END)
        self.elapsed_label.add_css_class("caption")
        self.elapsed_label.add_css_class("mono")
        from cast_widgets import SeekBar

        self.seekbar = SeekBar(self.seek_to, self._on_hover)
        self.remaining_label = Gtk.Label(label="--:--", xalign=1.0, ellipsize=Pango.EllipsizeMode.END)
        self.remaining_label.add_css_class("caption")
        self.remaining_label.add_css_class("mono")
        self.remaining_label.add_css_class("dim-label")
        clock_row.append(self.elapsed_label)
        clock_row.append(self.seekbar)
        clock_row.append(self.remaining_label)
        body.append(clock_row)
        self.thumbnail_strip = Gtk.ScrolledWindow()
        self.thumbnail_strip.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        thumbnail_tiles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        thumbnail_tiles.set_halign(Gtk.Align.CENTER)
        self.thumbnail_strip.set_child(thumbnail_tiles)
        self.thumbnail_strip.set_visible(False)
        self.thumbnail_buttons = []
        self.thumbnail_pictures = []
        self.thumbnail_times = []
        for index in range(5):
            tile = Gtk.Button()
            tile.add_css_class("flat")
            tile.set_size_request(112, 76)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            picture = Gtk.Picture()
            picture.set_content_fit(Gtk.ContentFit.COVER)
            picture.set_size_request(104, 54)
            time_label = Gtk.Label(label="", xalign=0.5)
            time_label.add_css_class("caption")
            content.append(picture)
            content.append(time_label)
            tile.set_child(content)
            tile.update_property([Gtk.AccessibleProperty.LABEL], ["Jump to preview frame"])
            tile.connect("clicked", self._on_thumbnail_clicked, index)
            thumbnail_tiles.append(tile)
            self.thumbnail_buttons.append(tile)
            self.thumbnail_pictures.append(picture)
            self.thumbnail_times.append(time_label)
        body.append(self.thumbnail_strip)

        transport = Gtk.Grid(column_spacing=8, row_spacing=8)
        transport.set_halign(Gtk.Align.CENTER)
        self.transport_grid = transport
        self.start_button = self._icon_button(
            "media-skip-backward-symbolic", "Back to start (Home)",
            "transport flat", self._back_to_start, size=22,
        )
        self.prev_button = self._icon_button("go-previous-symbolic", "Previous in queue (P)", "transport flat", self.on_prev, size=22)
        self.back30_button = self._text_button("−30", "Back 30 seconds (Shift+←)", self._skip_back30)
        self.back30_button.add_css_class("transport-step")
        self.back10_button = self._text_button("−10", "Back 10 seconds (←)", self._skip_back10)
        self.back10_button.add_css_class("transport-step")
        self.play_button = Gtk.Button()
        self.play_button.add_css_class("suggested-action")
        self.play_button.add_css_class("big-play")
        self.play_button.add_css_class("transport-primary")
        self.play_image = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.play_image.set_pixel_size(50)
        self.play_button.set_child(self.play_image)
        self.play_button.set_tooltip_text("Play / Pause (Space)")
        self.play_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Play or pause"]
        )
        self.play_button.connect("clicked", lambda _b: self.toggle_play())
        self.fwd10_button = self._text_button("+10", "Forward 10 seconds (→)", self._skip_forward10)
        self.fwd10_button.add_css_class("transport-step")
        self.fwd30_button = self._text_button("+30", "Forward 30 seconds (Shift+→)", self._skip_forward30)
        self.fwd30_button.add_css_class("transport-step")
        self.next_button = self._icon_button("go-next-symbolic", "Next in queue (N)", "transport flat", self.on_next, size=22)
        self.stop_button = self._icon_button("media-playback-stop-symbolic", "Stop (S)", "transport flat stop-control", self.stop_stream, size=22)
        self.transport_controls = (
            self.start_button, self.prev_button, self.back30_button,
            self.back10_button, self.play_button, self.fwd10_button,
            self.fwd30_button, self.next_button, self.stop_button,
        )
        for index, widget in enumerate(self.transport_controls):
            transport.attach(widget, index, 0, 1, 1)
        body.append(transport)
        repeat_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        repeat_row.set_halign(Gtk.Align.CENTER)
        self.mark_a_button = self._text_button("Mark A", "Set A–B loop start", self._mark_ab_start)
        self.mark_b_button = self._text_button("Mark B", "Set A–B loop end", self._mark_ab_end)
        self.clear_ab_button = self._text_button("Clear A–B", "Clear A–B loop", self._clear_ab_repeat)
        for button in (self.mark_a_button, self.mark_b_button, self.clear_ab_button):
            repeat_row.append(button)
        body.append(repeat_row)

        volume_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        volume_row.add_css_class("volume-row")
        self.mute_button = Gtk.ToggleButton()
        self.mute_button.set_icon_name("audio-volume-high-symbolic")
        self.mute_button.set_tooltip_text("Mute (M)")
        self.mute_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Mute"]
        )
        self.mute_button.add_css_class("flat")
        self.mute_button.connect("toggled", self._on_mute)
        self.volume_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume_scale.set_draw_value(False)
        self.volume_scale.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Volume"]
        )
        self.volume_scale.set_tooltip_text("Volume on the TV (Up / Down)")
        self.volume_scale.set_hexpand(True)
        self._syncing = True
        self.volume_scale.set_value(50)
        self._syncing = False
        slider_accessibility.sync_percent(self.volume_scale, Gtk, 50)
        self.volume_scale.connect("value-changed", self._on_volume_changed)
        self.volume_label = Gtk.Label(label="50%", xalign=1.0, ellipsize=Pango.EllipsizeMode.END)
        self.volume_label.add_css_class("caption")
        self.volume_label.add_css_class("mono")
        self.volume_label.set_width_chars(4)
        self.cc_button = Gtk.ToggleButton(label="CC")
        self.cc_button.add_css_class("flat")
        self.cc_button.set_tooltip_text("Toggle captions on the TV")
        self.cc_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Captions"]
        )
        self.cc_button.connect("toggled", self._on_cc_toggled)
        volume_row.append(self.mute_button)
        volume_row.append(self.volume_scale)
        volume_row.append(self.volume_label)
        volume_row.append(self.cc_button)
        body.append(volume_row)

        # Receiver: choose where to cast right next to the Cast button.
        receiver_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        receiver_row.add_css_class("receiver-row")
        tv_icon = Gtk.Image.new_from_icon_name("video-display-symbolic")
        tv_icon.add_css_class("dim-label")
        receiver_row.append(tv_icon)
        self.device_dropdown = Gtk.DropDown.new_from_strings([self.cfg["device"] or cast_targets.CHOOSE_RECEIVER])
        self.device_dropdown.set_hexpand(True)
        self.device_dropdown.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Receiver to cast to"]
        )
        self.device_dropdown.connect("notify::selected", self._on_device_selected)
        refresh = self._icon_button(
            "view-refresh-symbolic", "Scan the network for receivers", "flat", self.scan_devices,
        )
        refresh.set_valign(Gtk.Align.CENTER)
        receiver_row.append(self.device_dropdown)
        receiver_row.append(refresh)
        body.append(receiver_row)

        # A FlowBox wraps by itself, so the strip can never widen the window.
        action_row = Gtk.FlowBox()
        action_row.add_css_class("actions-strip")
        action_row.set_selection_mode(Gtk.SelectionMode.NONE)
        action_row.set_homogeneous(True)
        action_row.set_column_spacing(8)
        action_row.set_row_spacing(8)
        action_row.set_min_children_per_line(2)
        action_row.set_max_children_per_line(4)
        action_row.set_hexpand(True)
        self.action_grid = action_row
        open_button = Gtk.Button(label="Open media")
        self.open_button = open_button
        open_button.add_css_class("action-control")
        open_button.add_css_class("primary-action")
        open_button.set_tooltip_text("Choose a video or audio file (Ctrl+O)")
        open_button.connect("clicked", lambda _b: self.open_video())
        self.cast_button = Gtk.Button(label="Cast to TV")
        self.cast_button.add_css_class("action-control")
        self.cast_button.set_tooltip_text("Send the selected media to the chosen receiver")
        self.cast_button.connect("clicked", lambda _b: self.cast_selected())
        self.local_button = Gtk.Button(label="Play locally")
        self.local_button.add_css_class("action-control")
        self.local_button.set_tooltip_text("Play the selected file locally before casting")
        self.local_button.connect("clicked", lambda _b: self._play_locally())
        self.stop_tv_button = Gtk.Button(label="Stop TV")
        self.stop_tv_button.add_css_class("destructive-action")
        self.stop_tv_button.add_css_class("action-control")
        self.stop_tv_button.set_tooltip_text("Stop the cast on the TV (Ctrl+W)")
        self.stop_tv_button.set_sensitive(False)
        self.stop_tv_button.connect("clicked", lambda _b: self.stop_stream())
        self.action_controls = (
            open_button, self.cast_button, self.local_button, self.stop_tv_button,
        )
        for button in self.action_controls:
            action_row.append(button)
        for index in range(len(self.action_controls)):
            child = action_row.get_child_at_index(index)
            if child is not None:
                child.set_focusable(False)  # the button inside is the focus stop
                # GTK traps Tab when the only live stop shares a FlowBox with dead
                # children, so a disabled button disables its FlowBoxChild too.
                button = self.action_controls[index]
                child.set_sensitive(button.get_sensitive())
                button.connect("notify::sensitive", lambda b, _p, c=child: c.set_sensitive(b.get_sensitive()))
        body.append(action_row)
        return card


    def _build_live_levels(self) -> Gtk.Box:
        card, body = self._card(
            "Audio signal", "Real-time input, processed output and headroom."
        )
        card.add_css_class("meter-card")
        legend = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        for text in ("INPUT L / R", "OUTPUT L / R", "MASTER / 0 dBFS"):
            label = Gtk.Label(label=text)
            label.add_css_class("meter-legend")
            legend.append(label)
        body.append(legend)
        from cast_widgets import LevelMeter

        self.meter = LevelMeter()
        body.append(self.meter)
        self.levels_hint = Gtk.Label(label="Meter becomes active while analysing audio.", xalign=0.0, wrap=True)
        self.levels_hint.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.levels_hint.add_css_class("caption")
        body.append(self.levels_hint)
        return card


    def _build_console_card(self) -> Gtk.Box:
        card, body = self._card(
            "Activity", "Casting, encoder and connection events."
        )
        card.add_css_class("activity-card")
        card.set_vexpand(False)
        self.console_empty = Gtk.Label(
            label="No activity yet — events appear here when you start a cast.",
            xalign=0.0, wrap=False, ellipsize=Pango.EllipsizeMode.END,
        )
        self.console_empty.add_css_class("console-idle")
        body.append(self.console_empty)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(84)
        scroller.set_max_content_height(230)
        # Only the outer page should negotiate natural vertical size.
        # Inner list contents change asynchronously and can otherwise give
        # GtkBox contradictory min/natural height requests during relayout.
        scroller.set_propagate_natural_height(False)
        self.console_scroller = scroller
        self.console_list = Gtk.ListBox()
        self.console_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.console_list.add_css_class("boxed-list")
        scroller.set_child(self.console_list)
        body.append(scroller)
        clear = Gtk.Button(label="Clear activity")
        clear.set_halign(Gtk.Align.END)
        clear.add_css_class("flat")
        clear.connect("clicked", lambda _b: self._clear_console())
        self.console_clear_button = clear
        body.append(clear)
        self._refresh_console()
        return card


    def _build_queue(self) -> Gtk.Box:
        card, body = self._card("Up next")
        card.add_css_class("queue-card")
        card.set_vexpand(True)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_button = Gtk.Button(label="Add media")
        add_button.set_tooltip_text("Add videos or audio files to the queue (Ctrl+A)")
        add_button.connect("clicked", lambda _b: self.add_files())
        clear_button = self._icon_button(
            "edit-clear-all-symbolic", "Clear queue", "flat", self.clear_queue,
        )
        toolbar.append(add_button)
        toolbar.append(self._build_music_actions())
        toolbar.append(Gtk.Box(hexpand=True))
        self.queue_remove_selected_button = Gtk.Button(label="Remove (0)")
        self.queue_remove_selected_button.set_sensitive(False)
        self.queue_remove_selected_button.set_tooltip_text(
            "Select queue rows to remove several items without stopping playback")
        self.queue_remove_selected_button.connect(
            "clicked", lambda _button: self._remove_selected_queue_items())
        toolbar.append(self.queue_remove_selected_button)
        toolbar.append(clear_button)
        body.append(toolbar)
        body.append(self._build_music_import_status())

        self.queue_search = Gtk.SearchEntry()
        self.queue_search.set_placeholder_text("Search filenames or folders…")
        self.queue_search.set_tooltip_text("Filter the queue without changing playback order (Ctrl+F)")
        self.queue_search.connect("search-changed", self._on_queue_search)
        body.append(self.queue_search)
        self.queue_no_matches = Gtk.Label(label="No videos match your search.", xalign=0.0)
        self.queue_no_matches.add_css_class("dim-label")
        self.queue_no_matches.set_visible(False)
        body.append(self.queue_no_matches)

        # Summary on the left, auto-play on the right: one calm status line.
        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        meta_row.add_css_class("queue-meta")
        self.queue_summary = Gtk.Label(label="", xalign=0.0, ellipsize=3)
        self.queue_summary.add_css_class("caption")
        self.queue_summary.add_css_class("dim-label")
        self.queue_summary.set_visible(False)
        auto_label = Gtk.Label(label="Auto-play next")
        auto_label.add_css_class("caption")
        self.autonext_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.autonext_switch.set_active(bool(self.cfg["autonext"]))
        self.autonext_switch.set_tooltip_text("Start the next queued item when this one ends")
        self.autonext_switch.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Auto-play next item"]
        )
        self.autonext_switch.connect("notify::active", self._on_autonext)
        meta_row.append(self.queue_summary)
        meta_row.append(Gtk.Box(hexpand=True))
        meta_row.append(auto_label)
        meta_row.append(self.autonext_switch)
        body.append(meta_row)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(140)
        scroller.set_max_content_height(360)
        # The side panel flips these (natural height when stacked, expand
        # when beside the player) in PanelMixin._refresh_responsive_layout.
        scroller.set_propagate_natural_height(False)
        scroller.set_vexpand(True)
        self.queue_scroller = scroller
        self.queue_list = self._create_queue_list()
        self._install_queue_drop_target(self.queue_list)
        scroller.set_child(self.queue_list)
        body.append(scroller)

        # A compact, purposeful empty state instead of a vacant card.
        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        empty.add_css_class("empty-state")
        empty.set_halign(Gtk.Align.FILL)
        empty.set_valign(Gtk.Align.CENTER)
        empty.set_vexpand(True)
        emblem = Gtk.Image.new_from_icon_name("view-list-symbolic")
        emblem.set_pixel_size(28)
        emblem.add_css_class("empty-icon")
        emblem.set_halign(Gtk.Align.CENTER)
        empty.append(emblem)
        title = Gtk.Label(label="Queue is empty")
        title.add_css_class("empty-title")
        empty.append(title)
        subtitle = Gtk.Label(
            label="Add videos or music, or drop files here. Double-click an item to cast it.",
            wrap=True,
        )
        subtitle.set_justify(Gtk.Justification.CENTER)
        subtitle.add_css_class("empty-subtitle")
        empty.append(subtitle)
        self.queue_empty = empty
        body.append(empty)
        self._rebuild_queue()
        return card


    def _build_device_card(self) -> Gtk.Box:
        card, body = self._card(
            "Receiver", "Google Cast or DLNA/UPnP renderer on your network. "
            "Choose the receiver in the player, next to Cast to TV."
        )
        card.add_css_class("device-card")
        row_status = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        icon = Gtk.Image.new_from_icon_name("video-display-symbolic")
        icon.set_pixel_size(20)
        row_status.append(icon)
        self.device_status_badge = Gtk.Label(label="DISCOVERING")
        self.device_status_badge.add_css_class("device-badge")
        row_status.append(self.device_status_badge)
        row_status.append(Gtk.Box(hexpand=True))
        scan = Gtk.Button(label="Scan again")
        scan.add_css_class("flat")
        scan.set_tooltip_text("Scan the network for receivers")
        scan.connect("clicked", lambda _b: self.scan_devices())
        row_status.append(scan)
        body.append(row_status)
        self.device_detail = Gtk.Label(
            label="Searching for Google Cast receivers…", xalign=0.0,
            wrap=True,
        )
        self.device_detail.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.device_detail.add_css_class("section-caption")
        body.append(self.device_detail)

        manual_title = Gtk.Label(label="Add a receiver by address", xalign=0.0)
        manual_title.add_css_class("setting-group")
        body.append(manual_title)
        manual = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cast_ip_entry = Gtk.Entry()
        self.cast_ip_entry.set_placeholder_text("Cast receiver IPv4 (e.g. 192.168.1.40)")
        self.cast_ip_entry.set_hexpand(True)
        self.cast_ip_entry.set_tooltip_text(
            "For Cast-enabled TVs not found by mDNS discovery. DLNA and AirPlay require other backends."
        )
        self.cast_ip_entry.connect("activate", lambda _entry: self._add_cast_target())
        self.add_ip_button = Gtk.Button(label="Add IP")
        self.add_ip_button.connect("clicked", lambda _button: self._add_cast_target())
        manual.append(self.cast_ip_entry)
        manual.append(self.add_ip_button)
        body.append(manual)
        # Explicit opt-in: no connection probes during UI creation or normal tests.
        self.network_check_button = Gtk.Button(label="Check connection")
        self.network_check_button.set_halign(Gtk.Align.START)
        self.network_check_button.set_tooltip_text(
            "Test the route to the selected receiver (sends a few local network packets)"
        )
        self.network_check_button.connect(
            "clicked", lambda _button: network_route_ui.start(self, Async.run)
        )
        body.append(self.network_check_button)
        self.network_detail = Gtk.Label(
            label="", xalign=0.0, wrap=True,
        )
        self.network_detail.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.network_detail.set_selectable(True)  # Copy second-host test URL.
        self.network_detail.add_css_class("section-caption")
        body.append(self.network_detail)
        return card


    def _build_portal_card(self) -> Gtk.Box:
        card, body = self._card(
            "Shared room", "Open this address on a phone on your local network to join the queue and control playback."
        )

        def caption(text: str, css: str = "section-caption") -> Gtk.Label:
            label = Gtk.Label(label=text, xalign=0.0, wrap=True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.add_css_class(css)
            return label

        from portal_room import clean_room_name

        room_settings = RoomSettings.from_config(self.cfg)
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.portal_room_name_label = Gtk.Label(
            label=clean_room_name(room_settings.name), xalign=0.0,
            wrap=True, hexpand=True,
        )
        self.portal_room_name_label.add_css_class("hero-title")
        name_row.append(self.portal_room_name_label)
        rename = Gtk.MenuButton(label="Rename")
        popover_name = Gtk.Popover()
        rename.set_popover(popover_name)
        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        popover_name.set_child(editor)
        entry = Gtk.Entry(placeholder_text="Room name", max_length=40)
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Room name"])
        editor.append(Gtk.Label(label="Room name", xalign=0.0))
        editor.append(entry)
        save = Gtk.Button(label="Save")
        editor.append(save)

        def apply_name(*_args):
            self._rename_portal_room(entry.get_text())
            popover_name.popdown()

        popover_name.connect("show", lambda *_args: entry.set_text(
            clean_room_name(RoomSettings.from_config(self.cfg).name)))
        entry.connect("activate", apply_name)
        save.connect("clicked", apply_name)
        name_row.append(rename)
        body.append(name_row)

        self.portal_status_label = Gtk.Label(
            label="Starting local portal…", xalign=0.0, wrap=True,
        )
        self.portal_status_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.portal_status_label.add_css_class("section-caption")
        body.append(self.portal_status_label)
        self.portal_activity_label = Gtk.Label(
            label="No client activity", xalign=0.0, wrap=True,
        )
        self.portal_activity_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.portal_activity_label.add_css_class("section-caption")
        self.portal_activity_label.add_css_class("dim-label")
        body.append(self.portal_activity_label)
        nearby_hosts = Gtk.Expander(label="Nearby SmoothCast hosts")
        self.portal_peers_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4,
        )
        self.portal_peers_box.append(Gtk.Label(
            label="Looking for SmoothCast hosts…", xalign=0.0, wrap=True,
        ))
        nearby_hosts.set_child(self.portal_peers_box)
        body.append(caption("ADDRESS", "setting-group"))
        self.portal_url_label = Gtk.Label(
            label="—", xalign=0.0, wrap=False, selectable=True,
            ellipsize=Pango.EllipsizeMode.END,
        )
        self.portal_url_label.add_css_class("mono")
        self.portal_url_label.set_hexpand(True)
        address_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        address_row.append(self.portal_url_label)
        self.portal_copy_button = Gtk.Button(label="Copy link", sensitive=False)
        self.portal_copy_button.connect("clicked", self._copy_portal_link)
        address_row.append(self.portal_copy_button)
        body.append(address_row)
        self.portal_qr_button = Gtk.MenuButton(label="Show QR code", sensitive=False)
        address_row.append(self.portal_qr_button)
        import mesh_ui
        address_row.append(mesh_ui.build_button(self))
        popover = Gtk.Popover()
        self.portal_qr_button.set_popover(popover)
        qr_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        popover.set_child(qr_content)
        self.portal_qr_picture = Gtk.Picture(
            alternative_text="QR code for the room link", can_shrink=False,
        )
        qr_content.append(self.portal_qr_picture)
        qr_content.append(Gtk.Label(
            label="Scan with your phone camera, then enter the room PIN.",
            xalign=0.0, wrap=True,
        ))

        connection_hint = Gtk.Label(
            label="Use the same Wi-Fi. If the link does not open, check your VPN "
                  "or whether guest Wi-Fi blocks connections between devices.",
            xalign=0.0, wrap=True,
        )
        connection_hint.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        connection_hint.add_css_class("dim-label")
        connection_hint.add_css_class("caption")
        body.append(connection_hint)
        body.append(caption("6-DIGIT ROOM PIN", "setting-group"))
        self.portal_pin_label = Gtk.Label(label="—", xalign=0.0, selectable=True)
        self.portal_pin_label.add_css_class("hero-title")
        self.portal_pin_label.add_css_class("mono")
        body.append(self.portal_pin_label)
        note = Gtk.Label(
            label="Anyone with this PIN can join the queue, vote and control playback. "
                  "The PIN changes when the portal restarts.",
            xalign=0.0, wrap=True,
        )
        note.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        note.add_css_class("dim-label")
        note.add_css_class("caption")
        body.append(note)
        body.append(caption("GUESTS", "setting-group"))
        guest_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.portal_guest_ids: tuple[str, ...] = ()
        self.portal_guest_dropdown = Gtk.DropDown.new_from_strings(["No guests connected"])
        self.portal_guest_dropdown.set_hexpand(True)
        self.portal_guest_dropdown.set_sensitive(False)
        self.portal_guest_dropdown.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Select a room guest to revoke"]
        )
        self.portal_revoke_button = Gtk.Button(label="Remove guest")
        self.portal_revoke_button.set_sensitive(False)
        self.portal_revoke_button.connect("clicked", self._portal_revoke_selected)
        guest_row.append(self.portal_guest_dropdown)
        guest_row.append(self.portal_revoke_button)
        body.append(guest_row)
        self.portal_end_access_button = Gtk.Button(label="Sign everyone out")
        self.portal_end_access_button.add_css_class("destructive-action")
        self.portal_end_access_button.set_tooltip_text(
            "Sign out every connected browser and rotate the room PIN; playback continues")
        self.portal_end_access_button.connect(
            "clicked", self._portal_confirm_end_access)
        self.portal_lock_button = Gtk.Button(label="Lock room")
        self.portal_lock_button.set_tooltip_text(
            "Refuse new guests; guests already in the room stay and playback continues")
        self.portal_lock_button.connect("clicked", self._portal_toggle_lock)
        body.append(self.portal_lock_button)
        body.append(self.portal_end_access_button)
        body.append(nearby_hosts)
        return card

    def _build_details_card(self) -> Gtk.Box:
        card, body = self._card(
            "Stream diagnostics", "A live technical readout of the current session."
        )
        card.add_css_class("diagnostics-card")
        grid = Gtk.Grid(row_spacing=11, column_spacing=16)
        grid.set_valign(Gtk.Align.START)
        grid.set_column_homogeneous(False)
        self.detail_labels: dict[str, Gtk.Label] = {}
        rows = [
            ("state", "State"), ("mode", "Mode"), ("encoder", "Encoder"),
            ("position", "Position"), ("buffer", "Buffer health"),
            ("segments", "Encoder segments"), ("throughput", "HTTP throughput"),
            ("hls_latency", "HLS response time"), ("decoder", "Receiver decoder"),
            ("served_segments", "Segments served"), ("recoveries", "Recoveries"),
            ("resolution", "Video"), ("audio", "Audio"),
            ("subs", "Subtitles"), ("file", "File"), ("url", "Stream URL"),
        ]
        row_index = 0
        for index, (key, label) in enumerate(rows):
            if index in (0, 11):
                if index:
                    sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                    sep.add_css_class("mini-divider")
                    grid.attach(sep, 0, row_index, 3, 1)
                    row_index += 1
                heading = Gtk.Label(
                    label="PLAYBACK & STREAM HEALTH" if index == 0 else "MEDIA & OUTPUT",
                    xalign=0.0,
                )
                heading.add_css_class("detail-section")
                grid.attach(heading, 0, row_index, 3, 1)
                row_index += 1
            key_label = Gtk.Label(label=label, xalign=0.0)
            key_label.add_css_class("detail-key")
            value_label = Gtk.Label(
                label="—", xalign=0.0, wrap=False, selectable=True,
                ellipsize=Pango.EllipsizeMode.END,
            )
            value_label.set_max_width_chars(32)
            value_label.set_width_chars(1)
            value_label.add_css_class("detail-value")
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            if key == "url":
                copy_button = self._icon_button(
                    "edit-copy-symbolic", "Copy stream URL", "flat", self._copy_url, size=14
                )
                copy_button.set_valign(Gtk.Align.START)
                copy_button.set_visible(False)
                grid.attach(copy_button, 2, row_index, 1, 1)
                self.copy_url_button = copy_button
            self.detail_labels[key] = value_label
            row_index += 1
        body.append(grid)
        self._buffer_health = buffer_health.BufferHealth()
        self._last_stall_count = 0
        self._stream_health = stream_health.StreamHealth()
        self._health_restarts = 0
        from cast_widgets import BufferHealthGraph

        self.buffer_graph = BufferHealthGraph()
        body.append(self.buffer_graph)
        heading = Gtk.Label(label="PYTHON THREADS", xalign=0.0)
        heading.add_css_class("detail-section")
        body.append(heading)
        self.thread_status_label = Gtk.Label(
            label="Sampling live threads…", xalign=0.0, wrap=True, selectable=True,
        )
        self.thread_status_label.add_css_class("mono")
        self.thread_status_label.set_tooltip_text(
            "Python-visible thread liveness only; native libraries and child processes are separate."
        )
        body.append(self.thread_status_label)
        self._thread_status_at = float("-inf")
        return card


    def _measured_health_snapshot(self, session) -> dict:
        """Keep receiver state separate from HLS server measurements."""
        if session is None:
            self._stream_health.decoder_state("unknown")
        else:
            state = (self.device_state or "").lower()
            self._stream_health.decoder_state({"playing": "playing", "paused": "paused", "buffering": "buffering",
                                               "idle": "idle", "error": "error"}.get(state, "unknown"))
        restarts = getattr(self._stream_watchdog, "restarts", 0)
        while self._health_restarts < restarts:
            self._stream_health.recovered("encoder restart")
            self._health_restarts += 1
        return self._stream_health.snapshot()

    def _build_mesh_heartbeat_card(self) -> Gtk.Box:
        import mesh_heartbeat_ui

        self._heartbeat_card = mesh_heartbeat_ui.HeartbeatCard()
        self._refresh_mesh_heartbeat()
        return self._heartbeat_card.card

    def _refresh_mesh_heartbeat(self) -> None:
        card = getattr(self, "_heartbeat_card", None)
        if card is None:
            return
        service = getattr(self, "_mesh", None)
        beat = None
        if service is not None:
            try:
                beat = service.heartbeat_snapshot()
            except Exception:  # noqa: BLE001 - no heartbeat means no card data
                beat = None
        card.update(beat)


    def _card(self, title: str, subtitle: str = "") -> tuple[Gtk.Box, Gtk.Box]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        heading = Gtk.Label(label=title, xalign=0.0)
        heading.add_css_class("heading")
        card.append(heading)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0.0, wrap=True)
            sub.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            card.append(sub)
        return card, card


    def _switch_row(self, body, label, subtitle, active, callback) -> Gtk.Switch:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("setting-row")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title = Gtk.Label(label=label, xalign=0.0)
        title.add_css_class("label-strong")
        sub = Gtk.Label(label=subtitle, xalign=0.0, wrap=True)
        sub.add_css_class("dim-label")
        sub.add_css_class("caption")
        box.append(title)
        box.append(sub)
        box.set_hexpand(True)
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        switch.set_active(active)
        switch.update_property([Gtk.AccessibleProperty.LABEL], [label])
        switch.connect("notify::active", callback)
        switch.subtitle_label = sub
        row.append(box)
        row.append(switch)
        body.append(row)
        return switch


    def _icon_button(self, icon, tooltip, style_class, callback, size=16) -> Gtk.Button:
        button = Gtk.Button()
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(size)
        button.set_child(image)
        button.set_tooltip_text(tooltip)
        button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        for cls in style_class.split():
            button.add_css_class(cls)
        button.connect("clicked", lambda _b: callback())
        return button


    def _text_button(self, label, tooltip, callback) -> Gtk.Button:
        button = Gtk.Button(label=label)
        button.set_tooltip_text(tooltip)
        button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        button.add_css_class("pill")
        button.connect("clicked", lambda _b: callback())
        return button


    def _back_to_start(self) -> None:
        """Send the active cast, or the local preview, back to the start."""
        self.seek_to(0.0)


    def _seek_percent(self, tenth: int) -> None:
        """Seek to a tenth of the current film (transport digit shortcuts)."""
        duration = self.tracker.duration or (self.media.duration if self.media else 0.0)
        if not duration and self._preview_path and self.session is None:
            duration = self.queue_durations.get(self._preview_path, 0.0)
        if duration:
            self.seek_to(duration * tenth / 10.0)


    def _install_shortcuts(self) -> None:
        controller = Gtk.ShortcutController()

        def add(accel, callback):
            trigger = Gtk.ShortcutTrigger.parse_string(accel)
            action = Gtk.CallbackAction.new(lambda *args: (callback(), True)[1])
            controller.add_shortcut(Gtk.Shortcut.new(trigger, action))

        add("space", self.toggle_play)
        add("k", self.toggle_play)
        add("Home", self._back_to_start)
        add("Left", self._skip_back10)
        add("Right", self._skip_forward10)
        add("comma", self._skip_back1)
        add("period", self._skip_forward1)
        add("<Shift>Left", self._skip_back30)
        add("<Shift>Right", self._skip_forward30)
        add("j", self._skip_back10)
        add("l", self._skip_forward10)
        add("m", self.toggle_mute)
        add("question", self.action_shortcuts)
        add("Up", lambda: self._nudge_volume(5))
        add("Down", lambda: self._nudge_volume(-5))
        add("g", lambda: self._adjust_subtitle_delay(-1))
        add("h", lambda: self._adjust_subtitle_delay(1))
        add("<Shift>g", lambda: self._adjust_audio_delay(-1))
        add("<Shift>h", lambda: self._adjust_audio_delay(1))
        add("s", self.stop_stream)
        add("p", self.on_prev)
        add("n", self.on_next)
        add("<Control>f", self._focus_queue_search)
        for position in range(1, len(PANEL_TABS) + 1):
            add(f"<Alt>{position}", lambda n=position: self._show_panel_tab_number(n))
        for digit in range(1, 10):
            add(str(digit), lambda d=digit: self._seek_percent(d))
        self.add_controller(controller)


    def _focus_queue_search(self) -> None:
        """Ctrl+F: bring the queue forward, then focus its search box."""
        self._show_panel_tab("queue")
        self.queue_search.grab_focus()


    def _remember_normal_geometry(self) -> None:
        self._last_normal_size = responsive_layout.remember_normal_size(
            self.get_width(), self.get_height(), self._last_normal_size,
            fullscreen=self.is_fullscreen(), maximized=self.is_maximized(),
        )

    def _apply_color_scheme(self) -> None:
        appearance = AppearanceSettings.from_config(self.cfg)
        if appearance.auto_theme:
            import datetime
            dark = ui_theme.is_dark_hour(datetime.datetime.now().hour)
            scheme = Adw.ColorScheme.PREFER_DARK if dark else Adw.ColorScheme.FORCE_LIGHT
            Adw.StyleManager.get_default().set_color_scheme(scheme)
            return
        scheme = {
            "default": Adw.ColorScheme.DEFAULT,
            "force-light": Adw.ColorScheme.FORCE_LIGHT,
            "prefer-dark": Adw.ColorScheme.PREFER_DARK,
        }.get(appearance.color_scheme, Adw.ColorScheme.PREFER_DARK)
        Adw.StyleManager.get_default().set_color_scheme(scheme)


    def _set_device_badge(self, label: str, state: str = "") -> None:
        badge = self.device_status_badge
        previous_label = badge.get_text()
        for previous_class in ("online", "offline"):
            badge.remove_css_class(previous_class)
        if state in ("online", "offline"):
            badge.add_css_class(state)
        badge.set_text(label)
        picker = getattr(self, "device_dropdown", None)
        if picker is not None:
            for previous_class in ("receiver-online", "receiver-offline"):
                picker.remove_css_class(previous_class)
            if state in ("online", "offline"):
                picker.add_css_class(f"receiver-{state}")
        if label == "OFFLINE" and previous_label != "OFFLINE" and (
                self.session is not None or self.external):
            self._notify(notifications.DEVICE_LOST, self._device())


    def _notify(self, event: str, detail: str = "") -> None:
        """Keep playback alerts in-app; OS notifications create dock badges (#543).

        Adw.Toast never sends a shell notification or raises a window, while
        the bounded console retains the message after a toast expires.
        """
        try:
            active = bool(self.is_active())
        except Exception:  # noqa: BLE001 - unknown window state counts as inactive
            active = False
        if not notifications.should_notify(self.cfg, event, window_active=active):
            return
        title = notifications.event_title(event)
        if event == notifications.FINISHED:
            name = pathlib.Path(detail).name if detail else ""
            body = f"{name} finished playing." if name else "The cast finished."
        elif event == notifications.ERROR:
            body = detail or "The cast failed."
        else:
            body = f"{detail} stopped responding." if detail else "The receiver stopped responding."
        # Gio.Application.send_notification(None, ...) made every event a
        # separate, persistent GNOME notification; Ubuntu Dock counted them.
        # Keep visibility without registering anything with the desktop shell.
        self._console(f"{title}: {body}")
        try:
            self.toast(body, error=event != notifications.FINISHED)
        except Exception as exc:  # noqa: BLE001 - in-app alert is best-effort
            self._console(f"In-app playback alert unavailable: {exc}")


    def _set_chip(self, label: str, kind: str) -> None:
        for existing in ("idle", "playing", "paused", "buffering", "offline", "error"):
            self.state_chip.remove_css_class(existing)
        self.state_chip.add_css_class(kind)
        self.state_chip.set_text(label)


    def _set_levels_hint(self, text: str) -> None:
        hint = getattr(self, "levels_hint", None)
        if hint is not None:
            hint.set_text(text or "Meter becomes active while analysing audio.")


    def _console(self, text: str) -> None:
        """Append a timestamped line to the live casting status console."""
        import datetime
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.console_lines.append(f"[{stamp}] {text}")
        # Keep the console bounded so it never grows unboundedly.
        if len(self.console_lines) > 200:
            self.console_lines = self.console_lines[-200:]
        import console_log
        console_log.shared().add(text)  # redacted mirror for the web page (#3059)
        if getattr(self, "console_list", None) is not None:
            self._refresh_console()


    def _clear_console(self) -> None:
        self.console_lines = []
        import console_log
        console_log.shared().clear()
        self._refresh_console()


    def _refresh_console(self) -> None:
        list_box = self.console_list
        for child in list(list_box):
            list_box.remove(child)
        has_activity = bool(self.console_lines)
        self.console_empty.set_visible(not has_activity)
        self.console_scroller.set_visible(has_activity)
        self.console_clear_button.set_sensitive(has_activity)
        for line in self.console_lines[-60:]:
            text = Gtk.Label(label=line, xalign=0.0, ellipsize=Pango.EllipsizeMode.END)
            text.add_css_class("console-line")
            text.set_tooltip_text(line)
            text.set_selectable(True)
            list_box.append(text)


    def _update_details(self, snapshot: progress_model.Progress | None = None) -> None:
        thread_label = getattr(self, "thread_status_label", None)
        if thread_label is not None and time.monotonic() - self._thread_status_at >= 1.0:
            self._thread_status_at = time.monotonic()
            rows = async_jobs.thread_inventory()
            report = f"{len(rows)} Python threads reporting alive"
            if rows:
                report += "\n" + "\n".join(rows)
            if thread_label.get_text() != report:
                thread_label.set_text(report)
        session = self.session
        media = self.media
        # Reuse the snapshot the seekbar used this tick; neither path touches
        # the filesystem (a background Session sampler maintains the cache).
        if snapshot is None:
            snapshot = session.progress() if session else progress_model.EMPTY
        state_text = {
            "OFFLINE": "Offline",
            "IDLE": "Idle",
            "PLAYING": "Playing",
            "BUFFERING": "Buffering",
            "PAUSED": "Paused",
        }.get(self.device_state, self.device_state.title())
        if self.external:
            state_text += " (external stream)"
        mode_text = "—"
        encoder_text = "—"
        if session and session.state:
            mode_text = ("DLNA progressive MP4" if session.mode == "dlna" else (
                "Direct play (buffered)" if session.mode == "direct" else "Live transcode (HLS)"))
            if session.mode == "transcode":
                speed, fps = snapshot.speed_text, snapshot.fps_text
                engine = "libx264 (CPU)" if session.used_software_fallback else "h264 VAAPI"
                encoder_text = f"{engine} · {speed} · {fps} fps"
            else:
                encoder_text = "local MP4 preparation" if session.mode == "dlna" else "device-native"
        position, duration = self._portal_timing() if self.external else (
            self.tracker.value(), self.tracker.duration)
        position_text = "unknown" if position is None else (
            f"{fmt_time(position)} of {fmt_time(duration) if duration else 'unknown'}"
        )
        if self.tracker.known and session and session.mode == "transcode":
            position_text += " (estimated)"
        # Buffer health — how far ahead the encoder is from playback position.
        buffer_text = "—"
        ahead = None
        if session and session.mode == "transcode" and session.state:
            encoded = playback_state.absolute_encoded_position(
                session.state.offset, snapshot.out_time,
                self.tracker.duration or (media.duration if media else 0.0),
                speed=session.state.speed,
            )
            if encoded is not None and position is not None:
                ahead = encoded - position
                if ahead >= 0:
                    buffer_text = f"{fmt_time(ahead)} ahead"
                else:
                    buffer_text = f"{fmt_time(-ahead)} behind"
        # Segment count for HLS streams.
        segments_text = "—"
        seg_count = 0
        if session and session.mode == "transcode":
            seg_count = session.segment_count()
            segments_text = f"{seg_count} segment{'s' if seg_count != 1 else ''}"
        if session and session.mode == "transcode" and session.state:
            restarts = getattr(self._stream_watchdog, "restarts", 0)
            if restarts < self._last_stall_count:
                self._last_stall_count = restarts
            stalled = restarts > self._last_stall_count
            self._last_stall_count = restarts
            self._buffer_health.sample(ahead, seg_count, stalled=stalled)
        else:
            self._buffer_health.clear()
        self.buffer_graph.set_health(self._buffer_health)
        health = dict(stream_health_view.rows(
            hls_server.stream_health_snapshot(), self._measured_health_snapshot(session)))
        subtitle_text = "—"
        if session and session.state:
            if session.state.embedded_subtitle_index >= 0:
                track = next((t for t in media.subtitle_tracks
                              if t.index == session.state.embedded_subtitle_index), None) if media else None
                subtitle_text = f"{track.label if track else 'MKV'} (burned in)"
            elif session.state.subs:
                subtitle_text = pathlib.Path(session.state.subs).name + (" (burned in)" if session.state.burn_subs else "")
            else:
                subtitle_text = "off"
        elif self._active_subs():
            subtitle_text = pathlib.Path(self._active_subs()).name + " (ready)"
        else:
            subtitle_text = "off"
        url_text = session.state.stream_url if session and session.state and session.state.stream_url else "—"
        media_text = "—"
        if media:
            if media.is_audio_only:
                media_text = "Audio only"
            else:
                bits = [media.resolution, media.vcodec, media.pix_fmt]
                if media.size_label:
                    bits.append(media.size_label)
                media_text = " · ".join(bit for bit in bits if bit)
        audio_text = "—"
        if media:
            parts = [media.acodec or "unknown audio"]
            if media.channels:
                parts.append(f"{media.channels}ch")
            if media.audio_tracks > 1:
                parts.append(f"{media.audio_tracks} tracks")
            audio_text = " · ".join(parts)
        file_text = pathlib.Path(session.state.file).name if session and session.state else (
            pathlib.Path(self.now_playing).name if self.now_playing else "—"
        )
        values = {
            "state": state_text,
            "mode": mode_text,
            "encoder": encoder_text,
            "position": position_text,
            "buffer": buffer_text,
            "segments": segments_text,
            "throughput": health["Throughput"],
            "hls_latency": health["HLS latency"],
            "decoder": health["Decoder"],
            "served_segments": health["Segments"],
            "recoveries": health["Recoveries"],
            "resolution": media_text,
            "audio": audio_text,
            "subs": subtitle_text,
            "file": file_text,
            "url": url_text,
        }
        for key, value in values.items():
            label = self.detail_labels.get(key)
            if label is not None and label.get_text() != value:
                label.set_text(value)
                if key in ("file", "url"):
                    label.set_tooltip_text(value if value != "—" else None)
        url_available = bool(url_text and url_text != "—")
        if self.copy_url_button.get_visible() != url_available:
            self.copy_url_button.set_visible(url_available)
        if media is not None and not (session and session.state):
            self._set_now_playing_labels(media, None)
        self.subs_detail.set_text(self._subs_status_text())


    def _set_now_playing_labels(self, media, session) -> None:
        display_name = getattr(self, "_portal_queue_display_names", {}).get(str(media.path))
        # The session already carries the title sent to the receiver. Queue
        # edits and alias pruning must not rename an active stream.
        title = getattr(getattr(session, "state", None), "title", None)
        if not isinstance(title, str) or not title.strip():
            title = queue_metadata.media_title(media.path, media, display_name,
                                               fallback=pretty_title(media.path))
        meta = ([f"Audio · {media.acodec or 'unknown codec'}"]
                if media.is_audio_only else [media.resolution])
        if media.duration:
            meta.append(fmt_time(media.duration))
        if media.is_audio_only and media.channels:
            meta.append(f"{media.channels}ch")
        if media.vcodec:
            meta.append(media.vcodec)
        if media.size_label:
            meta.append(media.size_label)
        if session is not None and session.state:
            meta.append("DLNA/UPnP" if session.mode == "dlna" else (
                "direct play" if session.mode == "direct" else "live transcode"))
        text = " · ".join(bit for bit in meta if bit)
        if self.np_title.get_text() != title:
            self.np_title.set_text(title)
            self.np_title.set_tooltip_text(str(media.path))
        if self.np_meta.get_text() != text:
            self.np_meta.set_text(text)


    def _sync_room_glance(self) -> None:
        """Keep the target, next item and room presence visible on the player card."""
        values = getattr(self, "room_glance_values", None)
        if not isinstance(values, dict):
            return
        device = str((getattr(self, "cfg", {}) or {}).get("device") or "").strip()
        target = device or "No screen selected"
        queue = list(getattr(self, "queue", ()) or ())
        current = getattr(self, "now_playing", None)
        if current in queue:
            queue = queue[queue.index(current) + 1:]
        if queue:
            next_title = pretty_title(pathlib.Path(queue[0]))
            if len(queue) > 1:
                next_title += f" · +{len(queue) - 1} more"
        else:
            next_title = "Nothing waiting"
        guests = tuple(getattr(self, "portal_guest_online_names", ()) or ())
        people = "Just you" if not guests else "You, " + ", ".join(guests[:2])
        if len(guests) > 2:
            people += f" +{len(guests) - 2} more"
        for key, text in (("target", target), ("next", next_title), ("people", people)):
            label = values.get(key)
            if label is not None and label.get_text() != text:
                label.set_text(text)


    def _update_header_subtitle(self) -> None:
        state = state_labels.present(self.device_state).short.lower()
        if self.external and state not in {"offline", "ready", "unknown", "error"}:
            state = "playing on TV"
        device = self._device()
        subtitle = f"{device} · {state}" if device else "No receiver selected"
        tooltip = f"Running {APP_NAME} {version.running_label()}"
        if self.update_notice:
            subtitle += (" · restart to apply" if getattr(self, "_installed_version_stale", False)
                         else " · update information")
            tooltip += f"\n{self.update_notice}"
        self.title_widget.set_subtitle(subtitle)
        self.title_widget.set_tooltip_text(tooltip)


    def _update_transport_icon(self) -> None:
        playing = self.device_state in {"PLAYING", "BUFFERING"}
        if self.session is None and not self.external:
            stream = self._local_stream()
            playing = bool(stream is not None and stream.get_playing())
        name = "media-playback-pause-symbolic" if playing else "media-playback-start-symbolic"
        if self._play_icon_name != name:
            self._play_icon_name = name
            self.play_image.set_from_icon_name(name)


    def toast(self, message: str, *, error: bool = False, action=None) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(3 if not error else 5)
        if action is not None:  # (label, callback): one explicit user-chosen button
            label, callback = action
            toast.set_button_label(label)
            toast.set_timeout(10)
            toast.connect("button-clicked", lambda _toast: callback())
        if error:
            toast.set_priority(Adw.ToastPriority.HIGH)
        self.toasts.add_toast(toast)


    def _copy_url(self) -> None:
        url = self.detail_labels["url"].get_text()
        if url and url != "—":
            self.get_clipboard().set(url)
            self.toast("Stream URL copied")


    def _refresh_controls(self) -> None:
        # Queue rows are retained during playback changes; update the spoken
        # current/queued state without an O(n) rebuild on every status refresh.
        if hasattr(self, "queue_list"):
            queue_accessibility.sync_rows(self, Gtk)
        self._sync_room_glance()
        online = self.device_state != "OFFLINE"
        playing = self.device_state in {"PLAYING", "BUFFERING"}
        paused = self.device_state == "PAUSED"
        busy = self.busy
        self._refresh_bulk_queue_remove()
        # Keep transport enabled until the receiver finishes its buffered HLS.
        active = bool(self.session is not None and self.session.state is not None) or self.external
        ready_to_cast = self.now_playing is not None or (
            self.selected_index is not None and 0 <= self.selected_index < len(self.queue)
        )
        # An explicit cast attempt can wake/reconnect a previously offline
        # receiver. A failed background poll is not a permanent cast veto.
        # Keep Cast available as an entry point on first load: with no selected
        # media cast_selected opens the picker, and a missing receiver is
        # explained by the normal cast path. Discovery must not gate the UI.
        self.cast_button.set_sensitive(not busy)
        # Make the next useful action unmistakable: Open when empty, Cast when
        # a local video is ready. Avoid a bright, inert Cast button on startup.
        if ready_to_cast:
            self.open_button.remove_css_class("primary-action")
            self.cast_button.add_css_class("primary-action")
        else:
            self.cast_button.remove_css_class("primary-action")
            self.open_button.add_css_class("primary-action")
        restart_pending = getattr(self, "_restart_token", None) is not None
        self.stop_tv_button.set_sensitive(
            (active and not busy) or (restart_pending and self.session is not None and not self.external))
        local_ready = action_state.local_preview_ready(
            self._preview_path, self.session, self.external)
        can_play = action_state.can_play_pause(
            self.device_state, self.session, self.external, self._preview_path, busy)
        # With no active media, Play is also the fast media-selection entry
        # point (_toggle_local_preview opens the picker in that state).
        if not busy and self.session is None and not self.external and self._preview_path is None:
            can_play = True
        self.play_button.set_sensitive(can_play)
        self.stop_button.set_sensitive(action_state.can_stop(
            self.device_state, self.session, self.external, self._preview_path,
            busy, self._dlna_cancel, restart_pending=restart_pending))
        can_seek = not busy and ((online and not self.external and self.tracker.known and active)
                                 or (local_ready and bool(self.media and self.media.duration)))
        for button in (self.start_button, self.back10_button, self.back30_button,
                       self.fwd10_button, self.fwd30_button):
            button.set_sensitive(can_seek)
        has_queue = bool(self.queue)
        index = self.queue.index(self.now_playing) if self.now_playing in self.queue else None
        self.prev_button.set_sensitive(not busy and (has_queue and (index is None or index > 0) or active))
        self.next_button.set_sensitive(not busy and has_queue and index is not None and index + 1 < len(self.queue))
        has_volume = action_state.can_volume(self.device_state, self._volume_control_available())
        for control in (self.volume_scale, self.mute_button):
            control.set_sensitive(has_volume)
        # Sensitivity is user feedback, not the security/ownership guard:
        # callbacks must independently reject changes during a cast.
        target_locked = bool(self.session is not None or self.busy
                             or self._cast_starting or self.external)
        self.device_dropdown.set_sensitive(not target_locked)
        self.cast_ip_entry.set_sensitive(not target_locked)
        self.add_ip_button.set_sensitive(not target_locked)
        self.device_dropdown.set_tooltip_text(
            "Stop this cast before switching receivers." if target_locked
            else "Choose a Cast or DLNA receiver"
        )
        embedded_burned = bool(
            self.session and self.session.state
            and self.session.state.embedded_subtitle_index >= 0
        )
        subtitle_burned = bool(self.session and self.session.state and self.session.state.burn_subs)
        dlna_active = bool(self.session and self.session.mode == "dlna")
        self.cc_button.set_sensitive(active and not busy and not subtitle_burned and not dlna_active)
        self.cc_button.set_tooltip_text(
            "DLNA captions are prepared in the MP4; recast to change them"
            if dlna_active else (
                "Captions are burned into video; change settings and recast to switch off"
                if subtitle_burned else "Toggle subtitles on the receiver"
            )
        )
        has_subs = (embedded_burned or bool(self._active_subs())
                    or bool(self.session and self.session.state and self.session.state.subs))
        self._syncing = True
        self.cc_button.set_active(has_subs and self.cfg["subs"] != "off")
        self._syncing = False
        self.local_button.set_sensitive(local_ready and not busy)
        stream = self._local_stream()
        if stream is not None and stream.get_playing():
            self.local_button.set_label("Pause preview")
        else:
            self.local_button.set_label("Play preview")
        self._set_chip(*self._status_chip(stream, local_ready, playing, paused))
        thumbnails = getattr(self, "_thumbnail_render_key", None)
        if thumbnails and thumbnails[0] is not None and thumbnails[0] != self._thumbnail_identity():
            self._refresh_thumbnail_strip(0.0, visible=False)
        self._publish_portal_status()
        app = getattr(self, "app", None)
        if getattr(app, "_mpris", None) is not None:
            app._mpris_tick()
        self._sync_ui_timers()
        self._update_panel_badges()


    def _status_chip(self, stream, local_ready: bool, playing: bool, paused: bool) -> tuple[str, str]:
        """One decision table for the status chip: (label, css kind)."""
        local_playing = stream is not None and stream.get_playing()
        if self.session is None and not self.external and local_playing:
            return state_labels.present("LOCAL_PLAYING").label, "playing"
        if local_ready:
            return ("Preview paused" if stream is not None else "Ready to preview"), "idle"
        if self.device_state == "OFFLINE":
            return state_labels.present("OFFLINE").short, "offline"
        if self.busy:
            return state_labels.present("PREPARING").label, "buffering"
        if self.external:
            return state_labels.present("EXTERNAL").short, "paused"
        if self.device_state == "BUFFERING":
            return state_labels.present("BUFFERING").label, "buffering"
        if playing:
            live = self.session and self.session.mode == "transcode"
            return ("Live" if live else state_labels.present("PLAYING").label), "playing"
        if paused:
            return state_labels.present("PAUSED").label, "paused"
        if local_playing:
            return state_labels.present("LOCAL_PLAYING").label, "playing"
        return state_labels.present("IDLE").label, "idle"

    def _refresh_direct_note(self) -> None:
        switch = getattr(self, "direct_switch", None)
        label = getattr(switch, "subtitle_label", None) if switch is not None else None
        if label is None:
            return
        if self.cfg["direct"] and self.cfg["audio"] != "original":
            label.set_text("Ignored while a sound enhancement is selected — the "
                           "enhancer needs the transcode pipeline")
        else:
            label.set_text("Instant seeking for H.264/AAC files")


    def _toggle_favourite(self) -> None:
        """Pin/unpin the selected file; ordered list, separate from recents."""
        path = self._selected_path()
        if not path:
            self.toast("Select a file to pin", error=True)
            return
        favourites = [p for p in RoomSettings.from_config(self.cfg).media_favourites if p != path]
        pinned = len(favourites) == len(RoomSettings.from_config(self.cfg).media_favourites)
        if pinned:
            favourites.insert(0, path)
        self.cfg["favourites"] = favourites[:16]
        save_config(self.cfg)
        self.menu_button.set_menu_model(self._build_menu())
        self.toast(f"{'Pinned' if pinned else 'Unpinned'}: {pathlib.Path(path).name}")


    def _note_device_used(self) -> None:
        """Remember the last successful receiver so the picker can sort by it."""
        target_settings = TargetSettings.from_config(self.cfg)
        self.cfg["device_last_used"] = cast_targets.record_use(
            dict(target_settings.last_used), target_settings.device, time.time())
        save_config(self.cfg)


    def _toggle_device_favourite(self) -> None:
        """Pin/unpin the current receiver so it stays at the top of the picker."""
        target_settings = TargetSettings.from_config(self.cfg)
        device = target_settings.device
        if not device:
            return
        favourites = [d for d in target_settings.favourites if d != device]
        pinned = len(favourites) == len(target_settings.favourites)
        if pinned:
            favourites.insert(0, device)
        self.cfg["device_favourites"] = favourites[:16]
        save_config(self.cfg)
        self.menu_button.set_menu_model(self._build_menu())
        self.toast(f"{'Pinned' if pinned else 'Unpinned'} receiver: {device}")


