"""Regression checks for GUI actions that must not clobber active TV state.

No GTK display is needed: inspect the exact MainWindow methods for unsafe
side effects that have previously broken queue navigation and autoplay.
"""
import inspect
import pathlib
import unittest

from gui_source import main_window_methods, requires_gui_modules
import queue_core


class PlayerActionSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.methods = main_window_methods()

    @requires_gui_modules("cast_queue.py")
    def test_busy_queue_next_does_not_preassign_current_media(self):
        for method in ("on_next", "on_prev"):
            with self.subTest(method=method):
                body = self.methods[method]
                self.assertNotIn("self.now_playing =", body)
                self.assertTrue("self._cast_path(" in body or "w._cast_path(" in body)

    def test_play_without_owned_session_uses_local_preview_not_tv(self):
        code = self.methods["toggle_play"]
        self.assertIn("if self.session is None and not self.external:", code)
        self.assertIn("self._toggle_local_preview()", code)
        self.assertNotIn("self.cast_selected()", code)
        self.assertIn("castctl.play(device)", code)  # only in the real session branch

    def test_completion_cleanup_does_not_stop_new_tv_content(self):
        code = self.methods["_on_finished"]
        self.assertIn("session.stop(device, send_stop=False)", code)
        self.assertNotIn("lambda: session.stop(device),", code)

    def test_end_of_playback_teardown_blocks_new_cast_until_finished(self):
        code = self.methods["_on_finished"]
        self.assertIn("self.busy = session is not None", code)
        self.assertIn("self._refresh_controls()", code)
        self.assertIn("def advance(_result=None):", code)
        self.assertIn("self.busy = False\n                if getattr(self, \"_closing\", False):", code)
        self.assertIn("return  # quitting: do not start another cast after shutdown began\n                self._cast_path(next_path, 0.0)", code)
        self.assertIn("def cleaned(_result):", code)
        self.assertIn("def failed(message):", code)
        self.assertIn("done=cleaned, failed=failed", code)

    @requires_gui_modules("cast_ui.py")
    def test_encoder_exit_does_not_release_cast_ownership(self):
        # FFmpeg can finish writing the HLS stream while the Chromecast still
        # consumes buffered segments. UI ownership must follow session state.
        controls = self.methods["_refresh_controls"]
        self.assertIn(
            "active = bool(self.session is not None and self.session.state is not None) or self.external",
            controls,
        )
        self.assertIn("local_ready = action_state.local_preview_ready(", controls)
        self.assertIn(
            "if session is None or session.state is None:",
            self.methods["seek_to"],
        )
        self.assertIn(
            "host.session and host.session.state is not None",
            inspect.getsource(queue_core.remove),
        )
        self.assertIn(
            "playback_state.hls_session_matches(",
            self.methods["_detect_external"],
        )

    @requires_gui_modules("cast_queue.py")
    def test_explicit_start_and_resume_are_distinct(self):
        gui = self.methods["_cast_path"]
        self.assertIn("offset: float | None = None", gui)
        self.assertIn("playback_state.start_offset(", gui)
        self.assertIn("self._cast_path(next_path, 0.0)", self.methods["_on_finished"])
        self.assertIn("w._cast_path(path, None)", self.methods["open_recent"])

    def test_idle_stop_sends_no_receiver_command(self):
        # Before the first poll (or any owned playback) Stop must not fall
        # through to castctl.stop/dlna.stop and disturb another app's cast.
        code = self.methods["stop_stream"]
        guard = 'self.device_state in {"IDLE", "OFFLINE", "UNKNOWN"}'
        self.assertIn(guard, code)
        self.assertIn("self._preview_path is not None", code)
        self.assertLess(code.index(guard), code.index("castctl.stop(device)"))
        self.assertLess(code.index(guard), code.index("session.stop(device, send_stop=send_stop)"))
        self.assertIn("playback_state.hls_session_matches(", code)

    def test_close_during_cast_startup_never_publishes_an_orphan(self):
        # _cast_path publishes its session in an async worker callback. If the
        # window closes first, that callback must retire local helpers (or keep
        # the saved session recoverable) instead of targeting a dead window.
        cast = self.methods["_cast_path"]
        self.assertIn("self._closing", cast)
        self.assertIn("session.stop(device, send_stop=False)", cast)
        self.assertLess(cast.index("if self._closing:"), cast.index("self.session = session"))
        self.assertIn("if self._closing:", cast[cast.index("def failed(message):"):])
        # _on_close delegates to the GTK-free core, which sets _closing (#3070).
        self.assertIn("lifecycle_core.shutdown(w", self.methods["_on_close"])
        core_src = (pathlib.Path(__file__).resolve().parents[1] / "src" / "lifecycle_core.py").read_text()
        self.assertIn("host._closing = True", core_src)

    @requires_gui_modules("cast_discovery.py")
    def test_manual_target_does_not_switch_tv_mid_cast(self):
        # Manual IPv4 entry (Return and Add IP) must obey the same ownership
        # rule as the dropdown: remember the target, never retarget mid-cast.
        code = self.methods["_add_cast_target"]
        guard = "w.session is not None or w.busy"
        self.assertIn(guard, code)
        self.assertLess(code.index(guard), code.index("add_manual_target("))
        self.assertIn("w.cast_ip_entry.set_text(\"\")", code)

    @requires_gui_modules("cast_ui.py")
    def test_gtk_tick_and_details_never_read_the_filesystem(self):
        # SC-069 #78: progress and segment counts are sampled in the background.
        tick = self.methods["_tick"]
        details = self.methods["_update_details"]
        for code in (tick, details):
            self.assertNotIn("ROOT.glob", code)
            self.assertNotIn("SEGMENT_GLOB", code)
        self.assertIn("self.session.progress()", tick)
        self.assertIn("self._update_details(snapshot)", tick)
        self.assertIn("segment_count()", details)
        self.assertIn("snapshot.out_time", details)


    @requires_gui_modules("cast_ui.py")
    def test_loop_all_and_shuffle_are_wired(self):
        # SC-120 #129: loop-all wraps the queue; shuffle permutes it in place.
        self.assertIn('app.loop-all', self.methods["_build_menu"])
        self.assertIn('app.shuffle-queue', self.methods["_build_menu"])
        self.assertIn(
            "repeat_all=playback.loop_all",
            self.methods["_on_finished"],
        )
        shuffle = self.methods["_shuffle_queue"]
        self.assertIn("playback_state.shuffle_order(", shuffle)
        self.assertIn("w._rebuild_queue()", shuffle)


    @requires_gui_modules("cast_ui.py")
    def test_custom_speed_is_wired_and_bounded(self):
        # SC-119 #128: a precise rate input within a safe range.
        self.assertIn("app.custom-speed", self.methods["_build_menu"])
        custom = self.methods["action_custom_speed"]
        self.assertIn("Gtk.SpinButton.new_with_range(0.25, 4.0", custom)
        self.assertIn("w._set_speed(spin.get_value())", custom)


    @requires_gui_modules("cast_ui.py")
    def test_file_favourites_are_wired(self):
        # SC-112 #121: pinned files kept separate from recents/receiver favourites.
        self.assertIn("Favourites", self.methods["_build_menu"])
        self.assertIn("app.favourite", self.methods["_build_menu"])
        toggle = self.methods["_toggle_favourite"]
        self.assertIn('self.cfg["favourites"]', toggle)
        self.assertIn("save_config(self.cfg)", toggle)
        open_fav = self.methods["_open_favourite"]
        self.assertIn("is_file()", open_fav)
        self.assertIn("open_paths(", open_fav)


    @requires_gui_modules("cast_ui.py")
    def test_receiver_favourites_and_last_used_are_wired(self):
        # SC-043 #52: pinned receivers first, sorted by last successful session.
        self.assertIn("app.pin-receiver", self.methods["_build_menu"])
        self.assertIn("cast_targets.ordered_names(", self.methods["_scan_done"])
        self.assertIn("self._note_device_used()", self.methods["_cast_path"])
        self.assertIn("cast_targets.record_use(", self.methods["_note_device_used"])


    @requires_gui_modules("cast_ui.py")
    def test_watch_history_is_wired(self):
        # SC-114 #123: bounded history with preview/cast distinction and clear.
        self.assertIn("app.clear-history", self.methods["_build_menu"])
        record = self.methods["_record_watch"]
        self.assertIn("watch_history.record(", record)
        self.assertIn('"resumed"', record)
        self.assertIn("duration=", record)
        self.assertIn("watch_history.fingerprint(", record)
        self.assertIn("tracks=", record)
        self.assertIn('self._record_watch("start")', self.methods["_cast_path"])
        self.assertIn('self._record_watch("completed")', self.methods["_on_finished"])
        self.assertIn('self._record_watch("stop")', self.methods["stop_stream"])


    @requires_gui_modules("cast_ui.py")
    def test_benchmark_wizard_is_wired(self):
        # SC-048 #57: measure encode speed off-thread and recommend a tier.
        self.assertIn("app.benchmark", self.methods["_build_menu"])
        bench = self.methods["action_benchmark"]
        self.assertIn("benchmark.run_probe(", bench)
        self.assertIn("benchmark.recommend(", bench)
        self.assertIn("Async.run(", bench)


if __name__ == "__main__":
    unittest.main()
