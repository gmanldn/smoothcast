"""Source-level guards for local pre-cast film inspection (GTK-free)."""
from __future__ import annotations

import ast
import re
from types import SimpleNamespace
import unittest

from gui_source import main_window_methods, requires_gui_modules

METHODS = {
    # Controller methods read ``w = self.w``; normalise so assertions use ``self``.
    name: re.sub(r"(?<![\w.])w\.", "self.",
                 src.replace('        w = getattr(self, "w", self)\n', ""))
    for name, src in main_window_methods().items()
}


class PreCastPreviewTests(unittest.TestCase):
    @requires_gui_modules("doomed")
    def test_file_selection_does_not_immediately_cast(self):
        self.assertIn("self.set_selection(path)", METHODS["_file_chosen"])
        self.assertNotIn("self._cast_path(", METHODS["_file_chosen"])

    def test_scrub_without_session_stays_local(self):
        seek = METHODS["seek_to"]
        self.assertIn("if session is None and self._preview_path is not None:", seek)
        local_branch = seek.split("if session is None and self._preview_path is not None:", 1)[1]
        self.assertLess(local_branch.index("self._queue_preview(target)"),
                        local_branch.index("return"))
        self.assertLess(local_branch.index("return"), local_branch.index("self._cast_path("))

    def test_cast_uses_explicit_preview_start_offset(self):
        cast = METHODS["cast_selected"]
        self.assertIn("self._preview_position", cast)
        self.assertIn("self._cast_path(pathlib.Path(path), start_at)", cast)

    @requires_gui_modules("doomed")
    def test_duration_and_frame_are_loaded_asynchronously(self):
        selection = METHODS["set_selection"]
        self.assertIn("streamer.ffprobe(", selection)
        self.assertIn("self.seekbar.set_state(self._preview_position, duration", selection)
        self.assertIn("self._queue_preview(self._preview_position)", selection)
        self.assertIn('Async.run(work, done=done, failed=failed, domain="media")', selection)

    @requires_gui_modules("doomed")
    def test_play_button_operates_on_embedded_video_not_chromecast(self):
        method = METHODS["toggle_play"]
        self.assertIn("self._toggle_local_preview()", method)
        local = method.split("if self.session is None and not self.external:", 1)[1]
        self.assertLess(local.index("self._toggle_local_preview()"),
                        local.index("device = self._device()"))
        builder = METHODS["_build_now_playing"]
        self.assertIn("self.local_video = Gtk.Video()", builder)
        self.assertIn("self.preview_overlay.add_overlay(self.local_video)", builder)

    def test_local_scrub_controls_embedded_stream_and_playhead(self):
        self.assertIn("stream.seek(int(target * 1_000_000))", METHODS["seek_to"])
        self.assertIn("stream.get_timestamp()", METHODS["_tick"])
        self.assertIn("stream.get_playing()", METHODS["_tick"])
        self.assertIn("self._preview_position", METHODS["_skip"])

    def test_cast_picks_up_current_local_playback_position(self):
        self.assertIn("stream.get_timestamp()", METHODS["cast_selected"])
        self.assertIn("self._unload_local_video()", METHODS["_cast_path"])
        self.assertIn("offset = max(0.0, stream.get_timestamp()", METHODS["_cast_path"])

    @requires_gui_modules("doomed")
    def test_duration_is_cached_without_reprobing_on_reselection(self):
        selection = METHODS["set_selection"]
        self.assertIn("self._media_cache.get(path)", selection)
        self.assertIn("queue_metadata.file_fingerprint(path)", selection)
        self.assertIn("current_fingerprint != fingerprint", selection)
        self.assertIn("if not cache_hit:", selection)
        self.assertIn("if self._preview_path == path:", selection)

    @requires_gui_modules("doomed")
    def test_preview_uses_shared_media_title_after_probe_and_cache_hit(self):
        selection = METHODS["set_selection"]
        self.assertIn("queue_metadata.media_title(path_result, media, name)", selection)
        self.assertIn("queue_metadata.media_title(path, self.media, display)", selection)
        self.assertIn("self.np_title.set_text(title)", selection)
        self.assertNotIn("pretty_title(", selection)

    @requires_gui_modules("doomed")
    def test_async_preview_callbacks_cannot_overwrite_active_playback(self):
        tree = ast.parse(METHODS["set_selection"])
        for name in ("done", "failed"):
            callback = next(node for node in ast.walk(tree)
                            if isinstance(node, ast.FunctionDef) and node.name == name)
            guard = next(node.test for node in callback.body
                         if isinstance(node, ast.If)
                         and "generation" in ast.unparse(node.test))
            condition = compile(ast.Expression(guard), "<preview guard>", "eval")
            for overrides, expected in (
                ({}, True), ({"busy": True}, False), ({"external": True}, False),
                ({"session": object()}, False), ({"now_playing": "other"}, False),
                ({"_preview_generation": 2}, False), ({"_preview_path": "other"}, False),
            ):
                with self.subTest(callback=name, overrides=overrides):
                    state = dict(_preview_generation=1, now_playing=None, session=None,
                                 busy=False, external=False, _preview_path="film")
                    state.update(overrides)
                    context = dict(self=SimpleNamespace(**state), generation=1,
                                   path="film", path_result="film")
                    self.assertEqual(eval(condition, context), expected)

    @requires_gui_modules("doomed")
    def test_local_preview_can_work_with_offline_cast_device(self):
        # The desktop and the web share one state rule (action_state); the pure
        # truth table lives in test_action_state. Here we guard the wiring.
        controls = METHODS["_refresh_controls"]
        self.assertIn("local_ready = action_state.local_preview_ready(", controls)
        self.assertIn("action_state.can_play_pause(", controls)
        self.assertIn("self.local_button.set_sensitive(local_ready", controls)

    @requires_gui_modules("doomed")
    def test_scrub_thumbnails_are_throttled_and_do_not_run_on_gtk_thread(self):
        self.assertIn("self._preview_busy", METHODS["_start_preview"])
        self.assertIn("Async.run(", METHODS["_start_preview"])
        self.assertIn("screenshot.preview_frame(", METHODS["_start_preview"])
        self.assertIn("delay = 180 if sparse else 1", METHODS["_queue_preview"])
        self.assertIn("owner_loop.source_remove(self._preview_timer_id)", METHODS["_queue_preview"])
        self.assertIn("not stream.is_seeking()", METHODS["_tick"])
        self.assertIn("self.elapsed_label.set_text(fmt_time(target))", METHODS["seek_to"])
        self.assertIn("Gdk.Texture.new_from_bytes(", METHODS["_start_preview"])


if __name__ == "__main__":
    unittest.main()
