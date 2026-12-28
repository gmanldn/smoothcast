"""Audio-only queue probe, preflight and HLS encoder regressions."""
from __future__ import annotations

from pathlib import Path
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import preflight
import reliability_metrics
import server as hls_server
import streamer
from fakecast.receiver import CastMessage, FakeCastReceiver, NS_MEDIA
from playback_state import next_media
from gui_source import main_window_methods, requires_gui_modules

# Reads only surviving engine modules: verified under SMOOTHCAST_GUI_ABSENT=doomed.
pytestmark = requires_gui_modules()


# Fixture encoders are host-dependent: Homebrew FFmpeg on hosted macOS lacks
# libvorbis (#4062). SmoothCast itself only decodes these codecs (every FFmpeg
# build ships the native decoders) and always encodes AAC, so fixtures fall back
# to FFmpeg's built-in encoder for the same codec instead of skipping.
FIXTURE_ENCODER_FALLBACKS = {
    "libvorbis": ("vorbis", ("-strict", "-2", "-ac", "2")),
    "libopus": ("opus", ("-strict", "-2", "-ac", "2", "-ar", "48000")),
}
_encoders: frozenset[str] | None = None


def available_encoders() -> frozenset[str]:
    global _encoders
    if _encoders is None:
        listing = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            check=True, capture_output=True, text=True, timeout=20,
        ).stdout
        _encoders = frozenset(
            fields[1] for fields in (line.split() for line in listing.splitlines())
            if len(fields) > 1 and fields[1] != "=" and len(fields[0]) == 6
            and fields[0][0] in "AVS"
        )
    return _encoders


def fixture_encoder_args(codec: str) -> list[str]:
    """Return ``-c:a`` args for ``codec``, or its built-in equivalent."""
    encoders = available_encoders()
    if codec in encoders:
        return ["-c:a", codec]
    fallback, extra = FIXTURE_ENCODER_FALLBACKS.get(codec, (None, ()))
    if fallback in encoders:
        return ["-c:a", fallback, *extra]
    raise AssertionError(f"host FFmpeg has neither {codec} nor a built-in fallback")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class AudioOnlyMediaTests(unittest.TestCase):
    def make_fixture(self, path: Path, codec: str) -> None:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=2.2", "-vn",
             *fixture_encoder_args(codec), "-y", str(path)],
            check=True, capture_output=True, timeout=20,
        )

    def test_fixture_encoder_falls_back_to_builtin_when_external_lib_missing(self):
        """A host without libvorbis/libopus still builds the probe fixtures (#4062)."""
        global _encoders
        saved = _encoders
        try:
            _encoders = frozenset({"aac", "flac", "vorbis", "opus"})
            self.assertEqual(fixture_encoder_args("libvorbis"),
                             ["-c:a", "vorbis", "-strict", "-2", "-ac", "2"])
            self.assertEqual(fixture_encoder_args("libopus")[:2], ["-c:a", "opus"])
            self.assertEqual(fixture_encoder_args("flac"), ["-c:a", "flac"])
            _encoders = frozenset({"aac"})
            with self.assertRaisesRegex(AssertionError, "neither libvorbis"):
                fixture_encoder_args("libvorbis")
        finally:
            _encoders = saved
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for codec, extra in FIXTURE_ENCODER_FALLBACKS.values():
                with self.subTest(codec=codec):
                    path = root / f"builtin-{codec}.ogg"
                    subprocess.run(
                        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                         "-i", "sine=frequency=440:duration=2.2", "-vn",
                         "-c:a", codec, *extra, "-y", str(path)],
                        check=True, capture_output=True, timeout=20,
                    )
                    media = streamer.ffprobe(path)
                    self.assertTrue(media.is_audio_only)
                    self.assertEqual(media.audio_streams[0].codec, codec)
                    self.assertFalse(media.direct_ok)
                    self.assertIn("AAC transcode", media.direct_reason)

    def test_media_probe_reads_case_insensitive_music_tags_and_track_totals(self):
        media = streamer.MediaInfo(Path("song.flac"))
        streamer._read_probe(media, {"format": {"duration": "12.5", "tags": {
            "TITLE": "  Song title ", "ARTIST": " Artist ", "ALBUM": " Record ",
            "TRACK": "3/12", "DISCNUMBER": "2/2",
        }}, "streams": [{"codec_type": "audio", "codec_name": "flac",
                        "channels": 2, "channel_layout": "stereo"}]})

        self.assertEqual((media.title, media.artist, media.album),
                         ("Song title", "Artist", "Record"))
        self.assertEqual((media.track_number, media.disc_number), (3, 2))
        self.assertEqual(media.duration, 12.5)

    def test_ffprobe_reads_embedded_music_tags(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "track.mp3"
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=0.5", "-metadata", "title=Song title",
                 "-metadata", "artist=Artist", "-metadata", "album=Album",
                 "-metadata", "track=3/12", "-metadata", "disc=2/2",
                 "-c:a", "libmp3lame", "-y", str(path)],
                check=True, capture_output=True, timeout=20,
            )

            media = streamer.ffprobe(path)

        self.assertEqual((media.title, media.artist, media.album),
                         ("Song title", "Artist", "Album"))
        self.assertEqual((media.track_number, media.disc_number), (3, 2))

    def test_mp3_flac_and_aac_are_probeable_as_audio_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fixtures = (("track.mp3", "libmp3lame", "mp3"),
                        ("track.flac", "flac", "flac"),
                        ("track.m4a", "aac", "aac"),
                        ("track-vorbis.ogg", "libvorbis", "vorbis"),
                        ("track-opus.ogg", "libopus", "opus"),
                        ("track.wav", "pcm_s16le", "pcm_s16le"),
                        ("track.aiff", "pcm_s16be", "pcm_s16be"))
            for name, encoder, expected_codec in fixtures:
                with self.subTest(name=name):
                    path = root / name
                    self.make_fixture(path, encoder)
                    media = streamer.ffprobe(path)
                    self.assertTrue(media.is_audio_only)
                    self.assertFalse(media.has_video)
                    self.assertEqual(media.vcodec, "")
                    self.assertEqual(media.audio_streams[0].codec, expected_codec)
                    self.assertGreater(media.duration, 2.0)
                    self.assertFalse(media.direct_ok)
                    self.assertIn("AAC transcode", media.direct_reason)

    def test_valid_audio_extension_does_not_make_corrupt_bytes_playable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "not-really-audio.mp3"
            path.write_bytes(b"not an MP3, despite the extension")
            with self.assertRaisesRegex(streamer.StreamError, "ffprobe could not read"):
                streamer.ffprobe(path)

    def test_audio_only_subtitle_choices_and_unqualified_dlna_fail_closed(self):
        media = streamer.MediaInfo(Path("track.mp3"), audio_only=True)
        subtitle = Path("captions.srt")
        self.assertEqual(
            streamer.audio_cast_options(media, "auto", subtitle, False),
            (None, False),
        )
        self.assertEqual(
            streamer.audio_cast_options(media, "off", subtitle, False),
            (None, False),
        )
        for mode in ("pick", "embedded"):
            with self.subTest(mode=mode), self.assertRaisesRegex(
                streamer.StreamError, "does not support subtitles",
            ):
                streamer.audio_cast_options(media, mode, subtitle, False)
        with self.assertRaisesRegex(streamer.StreamError, "DLNA receiver profile"):
            streamer.audio_cast_options(media, "auto", None, False, dlna=True)

    def test_audio_preflight_decodes_selected_track_without_video(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "track.flac"
            self.make_fixture(path, "flac")
            media = streamer.ffprobe(path)
            result = preflight.check_media(media)
            self.assertGreater(result.bytes_rendered, 0)
            self.assertEqual(result.sample_seconds, 0.8)

    def test_audio_hls_plan_maps_audio_and_never_constructs_video(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "track.flac"
            self.make_fixture(path, "flac")
            media = streamer.ffprobe(path)
            session = streamer.Session()
            proc = mock.MagicMock()
            proc.pid = 12345
            proc.poll.return_value = None
            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(streamer, "host_ip", return_value="192.168.1.9"), \
                 mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
                 mock.patch.object(streamer.video_policy, "make_plan") as video_plan, \
                 mock.patch.object(session, "_start_server"), \
                 mock.patch.object(session, "_wait_for_segments", return_value=True), \
                 mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep"), \
                 mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
                session.start_transcode(
                    media, 0, device="TV", quality="balanced",
                    audio_profile="original", subs_file=None,
                    burn_subs=False, title="Track",
                )
                args = list(popen.call_args_list[0].args[0])
            self.assertIn("-vn", args)
            self.assertEqual(args[args.index("-map") + 1], "0:a:0")
            self.assertEqual(args[args.index("-c:a") + 1], "aac")
            self.assertFalse(any(value == "-c:v" or value.startswith("-vf") for value in args))
            self.assertFalse(any(value.startswith("0:v") for value in args))
            video_plan.assert_not_called()

            # Execute the exact FFmpeg plan against synthetic audio, then let
            # the fake receiver fetch the resulting authenticated HLS playlist
            # and segments through SmoothCast's real HTTP handler.
            subprocess.run(args, cwd=root, check=True, capture_output=True, timeout=30)
            playlist = root / session._playlist_name
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries",
                 "stream=codec_type,codec_name", "-of", "json", str(playlist)],
                check=True, capture_output=True, text=True, timeout=15,
            )
            streams = json.loads(probe.stdout)["streams"]
            self.assertEqual(streams, [{"codec_name": "aac", "codec_type": "audio"}])

            token = session._playlist_name[len("movie-"):].split(".", 1)[0]
            token = token.removesuffix("-fmp4")
            fake_server = ThreadingHTTPServer(
                ("127.0.0.1", 0), hls_server.H,
            )
            with mock.patch.object(hls_server, "ROOT", root):
                hls_server.write_policy(
                    root, hls_server.make_policy("127.0.0.1", token=token),
                )
                serve_thread = threading.Thread(
                    target=fake_server.serve_forever, daemon=True,
                )
                serve_thread.start()
                receiver = FakeCastReceiver()

                class RecordingClient:
                    def __init__(self):
                        self.frames = []

                    def sendall(self, frame):
                        self.frames.append(frame)

                client = RecordingClient()
                request = CastMessage()
                request.protocol_version = CastMessage.CASTV2_1_0
                request.source_id = "sender-0"
                request.destination_id = "receiver-0"
                request.payload_type = CastMessage.STRING
                request.namespace = NS_MEDIA
                url = f"http://127.0.0.1:{fake_server.server_port}/{session._playlist_name}"
                data = {
                    "type": "LOAD",
                    "media": {
                        "contentId": url,
                        "contentType": "application/vnd.apple.mpegurl",
                        "streamType": "BUFFERED",
                    },
                }
                request.payload_utf8 = json.dumps(data)
                try:
                    receiver._handle(client, request, data)
                    deadline = time.monotonic() + 10
                    while not receiver.media_fetch_results and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertFalse(receiver.media_fetch_errors)
                    self.assertEqual(len(receiver.media_fetch_results), 1)
                    result = receiver.media_fetch_results[0]
                    self.assertTrue(result.ended)
                    self.assertGreater(result.segment_count, 0)
                    self.assertEqual(result.requests[0]["content_type"],
                                     "application/vnd.apple.mpegurl")
                finally:
                    receiver.stop()
                    fake_server.shutdown()
                    fake_server.server_close()
                    serve_thread.join(timeout=1)
                    session._stop_sampler()

    def test_mp3_and_aac_sources_use_audio_only_cast_transcode(self):
        """Common music inputs both take the receiver-compatible AAC path."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for filename, encoder in (("track.mp3", "libmp3lame"),
                                      ("track.m4a", "aac")):
                with self.subTest(filename=filename):
                    path = root / filename
                    self.make_fixture(path, encoder)
                    media = streamer.ffprobe(path)
                    session = streamer.Session()
                    proc = mock.MagicMock()
                    proc.pid = 12345
                    proc.poll.return_value = None
                    with mock.patch.object(streamer, "ROOT", root), \
                         mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
                         mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                         mock.patch.object(streamer, "host_ip", return_value="192.168.1.9"), \
                         mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
                         mock.patch.object(streamer.video_policy, "make_plan") as video_plan, \
                         mock.patch.object(session, "_start_server"), \
                         mock.patch.object(session, "_wait_for_segments", return_value=True), \
                         mock.patch.object(streamer, "_save_session"), \
                         mock.patch.object(streamer.time, "sleep"), \
                         mock.patch.object(session, "_await_receiver"), \
                         mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
                        session.start_transcode(
                            media, 0, device="speaker", quality="balanced",
                            audio_profile="original", subs_file=None,
                            burn_subs=False, title=filename,
                        )
                        args = list(popen.call_args_list[0].args[0])
                    self.assertIn("-vn", args)
                    self.assertEqual(args[args.index("-map") + 1], "0:a:0")
                    self.assertEqual(args[args.index("-c:a") + 1], "aac")
                    self.assertEqual(args[args.index("-i") + 1], str(path))
                    self.assertNotIn("-c:v", args)
                    video_plan.assert_not_called()

    def test_mixed_music_video_queue_keeps_order_across_audio_items(self):
        queue = ["song.mp3", "album.flac", "film.mkv", "track.m4a"]
        self.assertEqual(
            [next_media(item, queue, repeat_current=False, auto_next=True)
             for item in queue],
            ["album.flac", "film.mkv", "track.m4a", None],
        )

    def test_device_completion_casts_each_mixed_queue_successor(self):
        source = main_window_methods()["_on_finished"]
        namespace = {
            "pathlib": pathlib,
            "playback_state": __import__("playback_state"),
            "queue_successor": __import__("queue_successor"),
            "session_plan": __import__("session_plan"),
            "settings": __import__("settings"),
            "reliability_metrics": reliability_metrics,
            "Async": type("Async", (), {
                "run": staticmethod(lambda work, done=None, failed=None, **_kw:
                                     done(work()) if done else work()),
            }),
            "GLib": type("GLib", (), {
                "idle_add": staticmethod(lambda callback: callback()),
            }),
        }
        body = "class Extracted:\n" + "\n".join(
            "    " + line if line else "" for line in source.splitlines()
        )
        exec(compile(body, "<mixed-queue-completion>", "exec"), namespace)
        window = namespace["Extracted"]()
        queue = ["song.mp3", "album.flac", "film.mkv", "track.m4a"]
        window.queue = queue
        window.cfg = {"loop": False, "autonext": True, "loop_all": False}
        window.busy = False
        window.session = None
        window.now_playing = queue[0]
        window._finished_handled = False
        window._device = lambda: "Cast fake"
        window._record_watch = lambda *_args: None
        window._stop_monitor = lambda: None
        window._sync_encoder_supervision = lambda *_args: None
        window._set_levels_hint = lambda *_args: None
        window._refresh_controls = lambda: None
        window._rebuild_queue = lambda: None
        window._notify = lambda *_args: None
        window.toast = lambda *_args, **_kwargs: None
        window._cast_path = unittest.mock.Mock()

        class EndedSession:
            def stop(self, _device, *, send_stop):
                assert send_stop is False
                return True

        advanced = []
        for current in queue[:-1]:
            window.now_playing = current
            window.session = EndedSession()
            window._on_finished()
            advanced.append(window._cast_path.call_args.args)
        self.assertEqual(
            advanced,
            [(Path(queue[index]), 0.0) for index in range(1, len(queue))],
        )


    def test_queue_does_not_advance_once_the_window_is_closing(self):
        source = main_window_methods()["_on_finished"]
        namespace = {
            "pathlib": pathlib,
            "playback_state": __import__("playback_state"),
            "queue_successor": __import__("queue_successor"),
            "session_plan": __import__("session_plan"),
            "settings": __import__("settings"),
            "reliability_metrics": reliability_metrics,
            "Async": type("Async", (), {
                "run": staticmethod(lambda work, done=None, failed=None, **_kw:
                                     done(work()) if done else work()),
            }),
            "GLib": type("GLib", (), {
                "idle_add": staticmethod(lambda callback: callback()),
            }),
        }
        body = "class Extracted:\n" + "\n".join(
            "    " + line if line else "" for line in source.splitlines()
        )
        exec(compile(body, "<closing-queue-completion>", "exec"), namespace)
        window = namespace["Extracted"]()
        window.queue = ["a.mp4", "b.mp4"]
        window.cfg = {"loop": False, "autonext": True, "loop_all": False}
        window.busy = False
        window.now_playing = "a.mp4"
        window._finished_handled = False
        window._device = lambda: "Cast fake"
        for name in ("_record_watch", "_stop_monitor", "_sync_encoder_supervision",
                     "_set_levels_hint", "_refresh_controls", "_rebuild_queue",
                     "_notify", "toast"):
            setattr(window, name, lambda *_a, **_k: None)
        window._cast_path = unittest.mock.Mock()

        class EndedSession:
            def stop(self, _device, *, send_stop):
                window._closing = True  # the user quits during the cleanup
                return True

        window._closing = False
        window.session = EndedSession()
        window._on_finished()
        window._cast_path.assert_not_called()
        self.assertFalse(window.busy)


    def test_queue_does_not_advance_from_a_pending_idle_callback_once_closing(self):
        """No session to clean up: the advance runs from an owner-loop idle callback."""
        source = main_window_methods()["_on_finished"]
        pending = []
        namespace = {
            "pathlib": pathlib,
            "playback_state": __import__("playback_state"),
            "queue_successor": __import__("queue_successor"),
            "session_plan": __import__("session_plan"),
            "settings": __import__("settings"),
            "reliability_metrics": reliability_metrics,
            "Async": type("Async", (), {
                "run": staticmethod(lambda work, done=None, failed=None, **_kw:
                                     done(work()) if done else work()),
            }),
            "owner_loop": type("OwnerLoop", (), {
                "idle_add": staticmethod(pending.append),
            }),
        }
        body = "class Extracted:\n" + "\n".join(
            "    " + line if line else "" for line in source.splitlines()
        )
        exec(compile(body, "<closing-idle-advance>", "exec"), namespace)
        window = namespace["Extracted"]()
        window.queue = ["a.mp4", "b.mp4"]
        window.cfg = {"loop": False, "autonext": True, "loop_all": False}
        window.busy = True
        window.now_playing = "a.mp4"
        window._finished_handled = False
        window._device = lambda: "Cast fake"
        window.session = None
        for name in ("_record_watch", "_stop_monitor", "_sync_encoder_supervision",
                     "_set_levels_hint", "_refresh_controls", "_rebuild_queue",
                     "_notify", "toast"):
            setattr(window, name, lambda *_a, **_k: None)
        window._cast_path = unittest.mock.Mock()
        window._closing = False

        window._on_finished()
        self.assertEqual(len(pending), 1, "the advance must be deferred to the owner loop")
        window._cast_path.assert_not_called()
        window._closing = True  # the window starts closing while the idle callback waits
        pending[0]()
        window._cast_path.assert_not_called()
        self.assertFalse(window.busy)

        # The normal advance still casts the next item.
        pending.clear()
        window._closing = False
        window.busy = True
        window.now_playing = "a.mp4"
        window._finished_handled = False
        window._on_finished()
        pending[0]()
        window._cast_path.assert_called_once()
        self.assertFalse(window.busy)


if __name__ == "__main__":
    unittest.main()
