"""Playlist parsing, atomic saving and GTK menu wiring regression checks."""
from __future__ import annotations

from pathlib import Path
import inspect
import shutil
import sys
from tempfile import TemporaryDirectory
import textwrap
from types import SimpleNamespace
import unittest
from unittest import mock

from gui_source import combined_source, legacy_self, main_window_methods, requires_gui_modules

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import playlist_control
import queue_core

ROOT = Path(__file__).resolve().parents[1]


class PlaylistTests(unittest.TestCase):
    def test_save_rejects_unencodable_path_as_playlist_error_and_leaves_no_file(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            playlist = base / "p.m3u"
            for name in ("bad\ud800name.mp4", "bad\udc80name.mp4"):
                with self.assertRaises(playlist_control.PlaylistError):
                    playlist_control.save_playlist(playlist, [str(base / name)])
            self.assertEqual(list(base.iterdir()), [])

    def test_round_trip_preserves_local_track_order(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            first, second = base / "one.mp4", base / "two.mkv"
            first.touch()
            second.touch()
            playlist = base / "smoothcast_playlist.m3u"
            playlist_control.save_playlist(playlist, [str(first), str(second)])
            tracks, skipped = playlist_control.load_playlist(playlist)
            self.assertEqual(tracks, [str(first), str(second)])
            self.assertEqual(skipped, 0)
            self.assertEqual(playlist.read_text().splitlines()[0], "#EXTM3U")

    def test_round_trip_keeps_sibling_names_starting_with_hash_tilde_or_space(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            items = []
            for name in ("#41 intro.mp3", "~draft.mp4", " lead.mkv", "plain.mp4"):
                (base / name).write_bytes(b"x")
                items.append(str(base / name))
            playlist = base / "p.m3u"
            playlist_control.save_playlist(playlist, items)
            tracks, skipped = playlist_control.load_playlist(playlist)
            self.assertEqual(tracks, items)
            self.assertEqual(skipped, 0)

    def test_playlist_with_media_tree_survives_folder_move(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            old = base / "original"
            media = old / "movies"
            media.mkdir(parents=True)
            a, b = media / "first film.mkv", media / "second.mp4"
            a.write_bytes(b"first")
            b.write_bytes(b"second")
            playlist = old / "my queue.m3u"
            playlist_control.save_playlist(playlist, [str(b), str(a)])
            saved = playlist.read_text()
            self.assertIn("movies/second.mp4", saved.replace("\\", "/"))
            self.assertNotIn(str(old).replace("\\", "/"), saved.replace("\\", "/"))
            moved = base / "renamed"
            shutil.move(str(old), str(moved))
            tracks, skipped = playlist_control.load_playlist(moved / "my queue.m3u")
            self.assertEqual(tracks, [str(moved / "movies" / "second.mp4"),
                                      str(moved / "movies" / "first film.mkv")])
            self.assertEqual(skipped, 0)

    def test_windows_cross_drive_falls_back_to_absolute_media_path(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            film = base / "clip.mkv"
            film.touch()
            destination = base / "playlist.m3u"
            with mock.patch.object(playlist_control.os.path, "relpath",
                                   side_effect=ValueError("different Windows drive")):
                playlist_control.save_playlist(destination, [str(film)])
            self.assertIn(str(film.resolve()), destination.read_text())
            self.assertEqual(playlist_control.load_playlist(destination),
                             ([str(film.resolve())], 0))

    def test_playlist_export_rejects_newlines_before_writing(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "playlist.m3u"
            path.write_text("existing queue", encoding="utf-8")
            for bad in ("film\nother.mkv", "film\rother.mkv", "film\0other.mkv"):
                with self.subTest(bad=repr(bad)):
                    with self.assertRaises(playlist_control.PlaylistError):
                        playlist_control.save_playlist(path, [bad])
            self.assertEqual(path.read_text(), "existing queue")

    def test_relative_entries_comments_urls_and_duplicates(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            video = base / "my film.mp4"
            video.touch()
            playlist = base / "playlist.m3u"
            playlist.write_text(
                "#EXTM3U\n#EXTINF:120,Movie\nmy film.mp4\n"
                "my film.mp4\nmissing.mkv\nhttps://example.com/stream\n",
                encoding="utf-8",
            )
            tracks, skipped = playlist_control.load_playlist(playlist)
            self.assertEqual(tracks, [str(video.resolve())])
            self.assertEqual(skipped, 2)

    def test_missing_or_invalid_playlist_has_clear_error(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            with self.assertRaises(playlist_control.PlaylistError):
                playlist_control.load_playlist(base / "missing.m3u")
            playlist = base / "large.m3u"
            with playlist.open("wb") as fh:
                fh.truncate(4 * 1024 * 1024 + 1)
            with self.assertRaisesRegex(playlist_control.PlaylistError, "too large"):
                playlist_control.load_playlist(playlist)

    def test_empty_queue_rejected_without_overwriting_saved_playlist(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "playlist.m3u"
            file.write_text("previous data")
            with self.assertRaises(playlist_control.PlaylistError):
                playlist_control.save_playlist(file, [])
            self.assertEqual(file.read_text(), "previous data")

    def test_save_leaves_no_temp_and_failure_keeps_old_file(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            film = base / "film.mkv"
            film.touch()
            playlist = base / "p.m3u"
            playlist_control.save_playlist(playlist, [str(film)])
            self.assertEqual([p.name for p in base.iterdir() if p.name.endswith(".tmp")], [])
            old = playlist.read_bytes()
            with mock.patch.object(playlist_control.store, "_replace",
                                   side_effect=OSError("disk full")):
                with self.assertRaises(playlist_control.PlaylistError):
                    playlist_control.save_playlist(playlist, [str(film), str(film) + "2"])
            self.assertEqual(playlist.read_bytes(), old)
            self.assertEqual([p.name for p in base.iterdir() if p.name.endswith(".tmp")], [])

    def test_search_matches_casefolded_terms_without_reordering(self):
        paths = [
            "/films/Drama/The Grand Film.mkv",
            "/films/Comedy/Grand Day Out.mp4",
            "/films/Drama/Another Film.mp4",
        ]
        self.assertEqual(
            [p for p in paths if playlist_control.matches_query(p, "grand drama")],
            [paths[0]],
        )
        self.assertEqual(
            [p for p in paths if playlist_control.matches_query(p, "ANOTHER")],
            [paths[2]],
        )
        self.assertTrue(all(playlist_control.matches_query(p, "   ") for p in paths))
        self.assertFalse(playlist_control.matches_query(paths[0], "missing title"))

    def test_search_matches_display_title_and_original_source_terms(self):
        match = playlist_control.matches_query
        self.assertTrue(match("/uploads/opaque.mp4", "original film",
                              display_title="Original Film.mp4"))
        self.assertTrue(match("/music/opaque.flac", "artist music",
                              display_title="Artist — Track · Album"))
        self.assertTrue(match("/uploads/opaque.mp4", "OPAQUE"))
        self.assertFalse(match("/uploads/opaque.mp4", "different",
                               display_title="Original Film.mp4"))

    @requires_gui_modules("doomed")
    def test_queue_filter_preserves_original_index_and_focus_shortcut(self):
        source = legacy_self(combined_source())
        row_source = (ROOT / "src" / "queue_row_ui.py").read_text(encoding="utf-8")
        self.assertIn("self.queue_list = self._create_queue_list()", source)
        self.assertIn("Gtk.CustomFilter.new(w._queue_item_matches)", row_source)
        self.assertIn("row.set_tooltip_text(title)", row_source)
        self.assertNotIn("row.set_tooltip_text(path)", row_source)
        self.assertIn('add("<Control>f", self._focus_queue_search)', source)
        self.assertIn("self.queue_search.grab_focus()", source)

    def test_queue_reorder_keeps_selected_media_identity(self):
        # Moved selected entry, moved non-selected entry, and unrelated swap.
        self.assertEqual(playlist_control.selection_after_move(1, 1, 2), 2)
        self.assertEqual(playlist_control.selection_after_move(2, 1, 2), 1)
        self.assertEqual(playlist_control.selection_after_move(0, 1, 2), 0)
        self.assertIsNone(playlist_control.selection_after_move(None, 1, 2))

    @requires_gui_modules("queue_row_ui.py")
    def test_queue_drop_reorders_full_queue_and_keeps_selected_preview(self):
        methods = main_window_methods()
        import room_events
        import secrets
        namespace = {"playlist_control": playlist_control, "room_events": room_events, "secrets": secrets}
        for name in ("_move_queue", "_drop_queue_row"):
            exec(textwrap.dedent(methods[name]), namespace)
        queue_list = object()

        def item(path):
            return SimpleNamespace(path=path)

        host = SimpleNamespace(queue=["a", "hidden", "c", "d"], selected_index=1,
                               _preview_path="hidden", now_playing="c",
                               busy=False, _closing=False, queue_list=queue_list,
                               _rebuild_queue=mock.Mock(), _prewarm_queue_media=mock.Mock())
        host._move_queue = lambda index, delta: namespace["_move_queue"](host, index, delta)
        drop = namespace["_drop_queue_row"]
        self.assertTrue(drop(host, None, item("a"), 0, 30, 40, item("c")))
        self.assertEqual(host.queue, ["hidden", "c", "a", "d"])
        self.assertEqual(host.selected_index, 0)
        self.assertEqual((host._preview_path, host.now_playing), ("hidden", "c"))
        self.assertTrue(drop(host, None, item("d"), 0, 10, 40, item("hidden")))
        self.assertEqual(host.queue, ["d", "hidden", "c", "a"])
        self.assertEqual(host.selected_index, 1)

        self.assertFalse(drop(host, None, item("elsewhere"), 0, 30, 40, item("c")))
        self.assertFalse(drop(host, None, item("d"), 0, 30, 40, item("d")))
        host.busy = True
        self.assertFalse(drop(host, None, item("d"), 0, 30, 40, item("c")))
        host.busy, host._closing = False, True
        self.assertFalse(drop(host, None, item("d"), 0, 30, 40, item("c")))
        self.assertEqual(host.queue, ["d", "hidden", "c", "a"])
        self.assertEqual(host._rebuild_queue.call_count, 2)
        self.assertEqual(host._prewarm_queue_media.call_count, 2)

    def test_removal_keeps_selection_or_chooses_neighbour(self):
        self.assertEqual(playlist_control.selection_after_remove(3, 1, 4), 2)
        self.assertEqual(playlist_control.selection_after_remove(0, 1, 4), 0)
        self.assertEqual(playlist_control.selection_after_remove(2, 2, 4), 2)
        self.assertEqual(playlist_control.selection_after_remove(4, 4, 4), 3)
        self.assertIsNone(playlist_control.selection_after_remove(0, 0, 0))
        self.assertIsNone(playlist_control.selection_after_remove(None, 0, 4))

    @requires_gui_modules("cast_queue.py")
    def test_filtered_row_commands_use_stable_paths_not_visual_indexes(self):
        methods = main_window_methods()
        # The GTK drag-and-drop ``_move_queue`` (its only selection_after_move caller) went with the window.
        # Removal goes through the room event store and the shared selection rule.
        removal = inspect.getsource(queue_core.remove)  # logic moved out of the window (#2007)
        self.assertIn("queue_core.remove(", methods["_remove_queue"])
        self.assertIn('"remove", index', removal)
        self.assertIn("playlist_control.selection_after_remove(", removal)

    @requires_gui_modules("doomed")
    def test_actions_are_separate_and_load_uses_enqueue(self):
        source = combined_source()
        methods = main_window_methods()
        self.assertIn("def _toggle_loop", methods["_toggle_loop"])
        self.assertIn('self.cfg["loop"]', methods["_toggle_loop"])
        self.assertNotIn('self.cfg["loop"]', methods["_load_playlist"])
        self.assertNotIn("self.queue_draw()", methods["_load_playlist"])
        # The chooser lives in _load_playlist; enqueueing happens after the
        # off-thread parse succeeds in the chosen-file callback.
        self.assertIn("dialog.open(", methods["_load_playlist"])
        self.assertIn("w._enqueue(additions)", methods["_playlist_open_chosen"])
        self.assertIn('simple("loop", lambda *a: self._window()._toggle_loop())', source)



class HostileEntryRegressionTests(unittest.TestCase):
    """Found by tests/test_fuzz_parsers.py (#260)."""

    def test_unknown_home_directory_entry_is_skipped_not_fatal(self):
        with TemporaryDirectory() as work:
            playlist = Path(work) / "list.m3u"
            playlist.write_bytes(b"~\x01\n~no-such-user-xyz/film.mkv\n")
            items, skipped = playlist_control.load_playlist(playlist)
        self.assertEqual((items, skipped), ([], 2))


if __name__ == "__main__":
    unittest.main()


def test_a_playlist_of_endless_bogus_entries_is_bounded_not_a_minutes_long_hang(tmp_path, monkeypatch):
    # A 4 MiB playlist of ~500k bogus lines took ~97 s of resolve()+stat on the owner thread.
    total = 10_000 + 500
    (tmp_path / "bogus.m3u").write_text("\n".join(f"missing-{i}.mp3" for i in range(total)))
    good = tmp_path / "ok.mp3"
    good.write_bytes(b"x")
    (tmp_path / "late.m3u").write_text("\n".join([*(f"missing-{i}" for i in range(10_000)), "ok.mp3"]))
    resolved = []
    original = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: resolved.append(1) or original(self, *a, **k))
    items, skipped = playlist_control.load_playlist(tmp_path / "bogus.m3u")
    assert items == [] and skipped == total          # the surplus is reported, not silently dropped
    assert len(resolved) <= 10_000 + 1
    # Entries beyond the cap are skipped even if real: the bound is on lines examined.
    items, skipped = playlist_control.load_playlist(tmp_path / "late.m3u")
    assert items == [] and skipped == 10_000 + 1
