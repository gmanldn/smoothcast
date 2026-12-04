"""GTK-free HLS finalisation, resumed casting and receiver-ownership safety."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from gui_source import main_window_methods, requires_gui_modules

import playback_state
import streamer

# Reads only surviving engine modules: verified under SMOOTHCAST_GUI_ABSENT=doomed.
pytestmark = requires_gui_modules()


class HlsRecoveryTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        patch = mock.patch.object(streamer, "ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def playlist(self, *, complete=True, segment_bytes=b"ts", segment_name="segment-00000.ts"):
        (self.root / segment_name).write_bytes(segment_bytes)
        entries = [
            "#EXTM3U", "#EXT-X-TARGETDURATION:4",
            "#EXTINF:2.000,", segment_name,
        ]
        if complete:
            entries.append("#EXT-X-ENDLIST")
        (self.root / streamer.HLS_NAME).write_text(
            "\n".join(entries) + "\n", encoding="utf-8",
        )

    def saved(self):
        session = streamer.Session()
        session.state = streamer.SessionState(
            file="/movie.mkv", mode="transcode", offset=0.0,
            duration=2.0, device="TV", title="Film",
            stream_url="http://192.168.1.10:8767/movie.m3u8",
        )
        return session

    def test_finalized_one_segment_can_outlive_encoder(self):
        self.playlist()
        session = self.saved()
        proc = mock.Mock()
        proc.poll.return_value = -1
        session.ffmpeg = proc
        self.assertFalse(session.active())
        with mock.patch.object(streamer, "_server_healthy", return_value=True):
            self.assertTrue(session.recoverable_hls())

    def test_finalised_hls_recovers_on_the_advertised_fallback_port(self):
        self.playlist()
        session = self.saved()
        session.state.stream_url = "http://192.168.1.10:9107/movie.m3u8"
        response = mock.Mock(status=200)
        response.read.return_value = streamer.hls_server.HEALTH_BODY
        response.getheader.side_effect = lambda name, default=None: default
        with mock.patch.object(streamer, "HTTPConnection") as connect, \
             mock.patch.object(streamer.subprocess, "Popen") as launch:
            connect.return_value.getresponse.return_value = response
            connect.side_effect = lambda host, port, timeout: (
                connect.return_value if port == 9107 else mock.Mock(
                    getresponse=mock.Mock(side_effect=ConnectionRefusedError))
            )
            self.assertTrue(session.recoverable_hls())
            self.assertEqual(session.port, 9107)
            connect.assert_called_once_with("127.0.0.1", 9107, timeout=mock.ANY)
            self.assertGreater(connect.call_args.kwargs["timeout"], 0)
            self.assertLessEqual(connect.call_args.kwargs["timeout"], 0.4)
            launch.assert_not_called()

    def test_foreign_listener_on_the_advertised_port_is_rejected(self):
        self.playlist()
        session = self.saved()
        session.state.stream_url = "http://192.168.1.10:9107/movie.m3u8"
        response = mock.Mock(status=200)
        response.read.return_value = b"foreign HTTP server"
        with mock.patch.object(streamer, "HTTPConnection") as connect:
            connect.return_value.getresponse.return_value = response
            self.assertFalse(session.recoverable_hls())
            connect.assert_called_once_with("127.0.0.1", 9107, timeout=mock.ANY)
            self.assertGreater(connect.call_args.kwargs["timeout"], 0)
            self.assertLessEqual(connect.call_args.kwargs["timeout"], 0.4)

    def test_malformed_saved_stream_does_not_probe_a_listener(self):
        self.playlist()
        session = self.saved()
        for url in (
            "http://[bad:9107/movie.m3u8",
            "http://192.168.1.10:not-a-port/movie.m3u8",
            "http://192.168.1.10:65536/movie.m3u8",
            "http:///movie.m3u8",
            "https://192.168.1.10:9107/movie.m3u8",
            "http://name@192.168.1.10:9107/movie.m3u8",
        ):
            with self.subTest(url=url), \
                 mock.patch.object(streamer, "_server_healthy") as health, \
                 mock.patch.object(session, "_start_sampler"):
                session.state.stream_url = url
                session.restore(session.state)
                self.assertFalse(session.recoverable_hls())
                health.assert_not_called()

    def test_dead_or_missing_http_server_prevents_recovery(self):
        self.playlist()
        session = self.saved()
        with mock.patch.object(streamer, "_server_healthy", return_value=False):
            self.assertFalse(session.recoverable_hls())

    def test_unfinalized_or_missing_or_empty_segments_prevent_recovery(self):
        session = self.saved()
        with mock.patch.object(streamer, "_server_healthy", return_value=True):
            self.playlist(complete=False)
            self.assertFalse(session.recoverable_hls())
            self.playlist()
            (self.root / "segment-00000.ts").unlink()
            self.assertFalse(session.recoverable_hls())
            self.playlist(segment_bytes=b"")
            self.assertFalse(session.recoverable_hls())

    def test_hls_playlist_must_not_load_another_file(self):
        session = self.saved()
        with mock.patch.object(streamer, "_server_healthy", return_value=True):
            self.playlist(segment_name="../film.ts")
            self.assertFalse(session.recoverable_hls())
            outside = str((self.root.parent / "outside-segment.ts").resolve())
            self.playlist(segment_name=outside)
            self.assertFalse(session.recoverable_hls())

    def fmp4_playlist(self, count):
        generation = "a" * 32
        playlist = self.root / f"movie-{generation}-fmp4.m3u8"
        init = self.root / f"init-{generation}.mp4"
        init.write_bytes(b"init")
        names = [f"segment-{generation}-{index:05d}.m4s" for index in range(count)]
        for name in names:
            (self.root / name).write_bytes(b"segment")
        entries = ["#EXTM3U", f'#EXT-X-MAP:URI="{init.name}"']
        for name in names:
            entries.extend(("#EXTINF:2.0,", name))
        playlist.write_text("\n".join([*entries, "#EXT-X-ENDLIST", ""]), encoding="utf-8")
        session = self.saved()
        session.state.stream_url = f"http://192.168.1.10:8767/{playlist.name}"
        return session, playlist, init, self.root / names[-1]

    def test_completed_fmp4_checks_init_once_even_for_a_long_film(self):
        real_stat = Path.stat
        counts = []
        for length in (2, 2000):
            session, _, init, _ = self.fmp4_playlist(length)
            reads = []

            def inspect(path, *args, **kwargs):
                if path == init:
                    reads.append(path)
                return real_stat(path, *args, **kwargs)

            with (
                mock.patch.object(Path, "stat", autospec=True, side_effect=inspect),
                mock.patch.object(streamer, "_server_healthy", return_value=True),
            ):
                self.assertTrue(session.recoverable_hls())
            counts.append(len(reads))
        self.assertEqual(counts, [1, 1])

    def test_completed_fmp4_still_requires_the_right_init_and_last_segment(self):
        session, playlist, init, last = self.fmp4_playlist(3)
        source = playlist.read_text(encoding="utf-8")
        with mock.patch.object(streamer, "_server_healthy", return_value=True):
            last.unlink()
            self.assertFalse(session.recoverable_hls())
            last.write_bytes(b"segment")
            playlist.write_text(source.replace(init.name, "wrong.mp4"), encoding="utf-8")
            self.assertFalse(session.recoverable_hls())
            playlist.write_text(source, encoding="utf-8")
            init.write_bytes(b"")
            self.assertFalse(session.recoverable_hls())

    def test_live_encoder_still_uses_normal_active_path(self):
        session = self.saved()
        proc = mock.Mock()
        proc.poll.return_value = None
        session.ffmpeg = proc
        self.assertTrue(session.active())
        self.assertFalse(session.recoverable_hls())


class OwnershipTests(unittest.TestCase):
    URL = "http://192.168.1.10:8767/movie.m3u8"

    def test_saved_hls_url_and_optional_title_must_match(self):
        good = {"player_state": "PLAYING", "content_id": self.URL, "title": "Film"}
        self.assertTrue(playback_state.hls_session_matches(good, self.URL, "Film"))
        self.assertTrue(playback_state.hls_session_matches(
            {"player_state": "PAUSED", "content_id": self.URL}, self.URL, "Film",
        ))
        for value in (
            None, {}, {"player_state": "IDLE", "content_id": self.URL},
            {"player_state": "PLAYING", "title": "Film"},
            {"player_state": "PLAYING", "content_id": self.URL, "title": "Other"},
            {"player_state": "PLAYING", "content_id": self.URL + "?replaced=1"},
            {"player_state": "PLAYING", "content_id": "http://192.168.1.3:8767/movie.m3u8"},
            {"player_state": "OFFLINE", "content_id": self.URL},
        ):
            with self.subTest(value=value):
                self.assertFalse(playback_state.hls_session_matches(value, self.URL, "Film"))

    def test_gui_ownership_is_validated_in_worker_before_adoption(self):
        text = main_window_methods()["_adopt_session"]
        self.assertIn("state.device != self._device()", text)
        self.assertIn("session.recoverable_hls()", text)
        self.assertIn("playback_state.hls_session_matches(", text)
        self.assertIn("if info is not None:", text)


if __name__ == "__main__":
    unittest.main()
