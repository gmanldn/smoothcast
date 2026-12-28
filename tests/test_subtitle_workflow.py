"""GTK-independent checks for subtitle UI, cast and seek orchestration."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from gui_source import main_window_methods, requires_gui_modules

ROOT = Path(__file__).resolve().parents[1]
METHODS = main_window_methods()
sys.path.insert(0, str(ROOT / "src"))
import streamer


class SubtitleWorkflowTests(unittest.TestCase):
    def test_picker_and_drop_share_subtitle_selection(self):
        import cast_subtitle_files
        controller_src = (ROOT / "src" / "cast_subtitle_files.py").read_text(encoding="utf-8")
        self.assertIn("self._select_subtitle_file(gfile)", controller_src.split("def subs_file_chosen", 1)[1])
        save_config = mock.Mock()

        class Window(cast_subtitle_files.SubtitleFileController):
            def __init__(self):
                super().__init__(self, save=save_config)  # the test window is its own host

            def _drop_subtitle(self, *args):
                return self.drop_subtitle(*args)

        window = Window()
        window.cfg = {"subs": "auto", "subs_path": ""}
        window.toast = mock.Mock()
        window._dlna_renderer = mock.Mock(return_value=None)
        window._preview_path = None
        window.subs_dropdown = mock.Mock()
        window.subs_detail = mock.Mock()
        window._subs_status_text = mock.Mock(return_value="Using film.en.ass")

        def drop(paths):
            files = [SimpleNamespace(get_path=lambda path=path: path) for path in paths]
            return window.drop_subtitle(None, SimpleNamespace(get_files=lambda: files), 0, 0)

        with tempfile.TemporaryDirectory() as folder:
            subtitle = Path(folder) / "film.en.ass"
            subtitle.write_text(
                r"Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\i1}Hello",
                encoding="utf-8",
            )
            self.assertTrue(drop([str(subtitle)]))
            self.assertFalse(drop([str(subtitle), str(subtitle)]))
            self.assertFalse(drop([None]))
            self.assertFalse(drop([str(subtitle.with_suffix(".mp4"))]))
            self.assertFalse(drop([str(subtitle.with_suffix(".srt"))]))
        self.assertEqual(window.cfg, {"subs": "pick", "subs_path": str(subtitle)})
        window.subs_dropdown.set_selected.assert_called_once_with(2)
        window.subs_detail.set_text.assert_called_with(
            "film.en.ass · Language: en · Burn-in required\nHello"
        )
        save_config.assert_called_once_with(window.cfg)
        self.assertFalse(window._syncing)

    @requires_gui_modules("cast_settings.py")
    def test_mkv_text_track_selector_and_auto_fallback(self):
        build = METHODS["_build_settings_card"]
        self.assertIn('"Embedded (MKV track)"', build)
        self.assertIn("w.embedded_dropdown", build)
        tracks = METHODS["_update_embedded_choices"]
        self.assertIn("track.is_supported", tracks)
        self.assertIn("track.label", tracks)
        cast = METHODS["_cast_path"]
        self.assertIn('subs_mode == "auto" and subs_path is None', cast)
        self.assertIn("streamer.preferred_embedded_subtitle(media, requested)", cast)
        self.assertIn("embedded_subtitle_index=embedded.index", cast)

    def test_seek_restart_retains_embedded_subtitle(self):
        restart = METHODS["_restart_at"]
        self.assertIn("subtitle_restart.validate_restart(", restart)
        self.assertIn("embedded_subtitle_index=captions.embedded_index", restart)
        self.assertLess(restart.index("subtitle_restart.validate_restart("),
                        restart.index("session.stop(device, send_stop=False)"))

    @requires_gui_modules("cast_ui.py")
    def test_burned_captions_are_not_falsely_toggleable(self):
        controls = METHODS["_refresh_controls"]
        self.assertIn("not subtitle_burned", controls)
        self.assertIn("captions", controls.lower())
        self.assertIn("self.cc_button.set_sensitive", controls)

    def test_external_burn_in_staging_is_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            source = path / "chosen.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello", encoding="utf-8")
            with mock.patch.object(streamer, "ROOT", path):
                staged = streamer.Session()._stage_subs(source)
            self.assertEqual(staged.name, "burned_subs.srt")
            self.assertEqual(staged.read_text(encoding="utf-8"),
                             source.read_text(encoding="utf-8"))
            huge = path / "huge.srt"
            with huge.open("wb") as handle:
                handle.truncate(16 * 1024 * 1024 + 1)
            with mock.patch.object(streamer, "ROOT", path):
                with self.assertRaisesRegex(streamer.StreamError, "16 MiB"):
                    streamer.Session()._stage_subs(huge)
                with self.assertRaisesRegex(streamer.StreamError, "Unsupported"):
                    streamer.Session()._stage_subs(path / "invalid.exe")

    def test_unsupported_subtitle_formats_carry_catalogue_codes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            with mock.patch.object(streamer, "ROOT", path):
                with self.assertRaises(streamer.StreamError) as caught:
                    streamer.Session()._stage_subs(path / "invalid.exe")
                self.assertEqual(getattr(caught.exception, "code", None),
                                 "subtitle.format_unsupported")
                ass = path / "captions.ass"
                ass.write_text("[Script Info]\n", encoding="utf-8")
                with self.assertRaises(streamer.StreamError) as caught:
                    streamer.Session()._stage_subs(ass, receiver=True)
                self.assertEqual(getattr(caught.exception, "code", None),
                                 "subtitle.format_unsupported")


    def test_warm_srt_stage_skips_write_but_repairs_changed_or_incomplete_output(self):
        import subtitle_encoding

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            source = path / "film.srt"
            first = "1\n00:00:00,000 --> 00:00:01,000\nHello"
            second = first.replace("Hello", "World")
            source.write_text(first, encoding="utf-8")
            with mock.patch.object(streamer, "ROOT", path), \
                 mock.patch.object(subtitle_encoding.os, "replace",
                                   wraps=subtitle_encoding.os.replace) as replace:
                session = streamer.Session()
                staged = session._stage_subs(source)
                self.assertEqual(staged.read_text(encoding="utf-8"), first)
                replace.reset_mock()
                self.assertEqual(session._stage_subs(source), staged)
                replace.assert_not_called()

                source.write_text(second, encoding="utf-8")
                session._stage_subs(source)
                replace.assert_called_once()
                self.assertEqual(staged.read_text(encoding="utf-8"), second)

                staged.write_bytes(b"partial")
                replace.reset_mock()
                session._stage_subs(source)
                replace.assert_called_once()
                self.assertEqual(staged.read_text(encoding="utf-8"), second)


    def test_warm_raw_stage_preserves_bytes_and_repairs_incomplete_output(self):
        import subtitle_encoding

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            for extension in (".ass", ".ssa", ".vtt"):
                with self.subTest(extension=extension):
                    source = path / ("film" + extension)
                    # UTF-8 text is staged byte for byte, line endings included.
                    first = "caption\u20ac\r\n".encode("utf-8")
                    second = "changed\u20ac\r\n".encode("utf-8")
                    source.write_bytes(first)
                    with mock.patch.object(streamer, "ROOT", path), \
                         mock.patch.object(subtitle_encoding.os, "replace",
                                           wraps=subtitle_encoding.os.replace) as replace:
                        session = streamer.Session()
                        staged = session._stage_subs(source)
                        self.assertEqual(staged.read_bytes(), first)
                        replace.reset_mock()
                        session._stage_subs(source)
                        replace.assert_not_called()

                        source.write_bytes(second)
                        session._stage_subs(source)
                        replace.assert_called_once()
                        self.assertEqual(staged.read_bytes(), second)

                        staged.write_bytes(b"partial")
                        replace.reset_mock()
                        session._stage_subs(source)
                        replace.assert_called_once()
                        self.assertEqual(staged.read_bytes(), second)

                        source.write_bytes(b"")
                        replace.reset_mock()
                        with self.assertRaises(streamer.StreamError):
                            session._stage_subs(source)
                        replace.assert_not_called()
                        self.assertEqual(staged.read_bytes(), second)


if __name__ == "__main__":
    unittest.main()
