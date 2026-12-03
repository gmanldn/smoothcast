"""Fast, statically-embedded core regression tests.

Uses only the Python standard library (``unittest``): no GTK, no display, no
ffmpeg, no network, no third-party packages.  Imports the pure-python modules
directly so the suite runs in milliseconds on any machine.
"""
import contextlib
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import audio_monitor
import castctl
import server
import streamer
import version

RECEIVER_FAILED = "The receiver command failed. Check the receiver connection and try again."


class CastctlTests(unittest.TestCase):
    def test_find_catt_prefers_the_running_runtime(self):
        # The launcher provisions catt in the running interpreter's scripts
        # directory; that verified copy must win over a conflicting PATH catt.
        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory)
            (scripts / "catt").write_text("#!/bin/sh\n", encoding="utf-8")
            with mock.patch.object(castctl.sys, "executable", str(scripts / "python")), \
                 mock.patch.object(castctl.shutil, "which", return_value="/usr/bin/catt"):
                self.assertEqual(castctl._find_catt(), str(scripts / "catt"))

    def test_find_catt_falls_back_to_path(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(castctl.sys, "executable", str(Path(directory) / "python")), \
                 mock.patch.object(castctl.shutil, "which", return_value="/opt/bin/catt"):
                self.assertEqual(castctl._find_catt(), "/opt/bin/catt")

    def test_fmt_time(self):
        self.assertEqual(castctl.fmt_time(None), "--:--")
        self.assertEqual(castctl.fmt_time(0), "0:00")
        self.assertEqual(castctl.fmt_time(5), "0:05")
        self.assertEqual(castctl.fmt_time(65), "1:05")
        self.assertEqual(castctl.fmt_time(3661), "1:01:01")
        self.assertEqual(castctl.fmt_time(-3), "0:00")

    def test_player_state(self):
        self.assertEqual(castctl.player_state(None), "OFFLINE")
        self.assertEqual(castctl.player_state({}), "OFFLINE")
        self.assertEqual(castctl.player_state({"player_state": "PLAYING"}), "PLAYING")
        self.assertEqual(castctl.player_state({"player_state": "buffering"}), "BUFFERING")
        self.assertEqual(castctl.player_state({"player_state": "paused"}), "PAUSED")
        # Partial status updates must not look like an idle/ended film.
        self.assertEqual(castctl.player_state({"volume_level": 0.5}), "UNKNOWN")
        self.assertEqual(castctl.player_state({"player_state": None, "title": "Film"}), "UNKNOWN")
        self.assertEqual(castctl.player_state({"player_state": "BAD_STATE"}), "UNKNOWN")
        self.assertEqual(castctl.player_state({"player_state": " idle "}), "IDLE")

    def test_is_playing(self):
        self.assertFalse(castctl.is_playing(None))
        self.assertTrue(castctl.is_playing({"player_state": "PLAYING"}))
        self.assertTrue(castctl.is_playing({"player_state": "BUFFERING"}))
        self.assertFalse(castctl.is_playing({"player_state": "PAUSED"}))

    def test_is_seekable(self):
        self.assertFalse(castctl.is_seekable(None))
        self.assertFalse(castctl.is_seekable({}))
        self.assertFalse(castctl.is_seekable({"duration": 90}))
        self.assertFalse(castctl.is_seekable({"duration": 0, "current_time": 0}))
        self.assertTrue(castctl.is_seekable({"duration": 90, "current_time": 10}))

    def test_volume_percent(self):
        self.assertIsNone(castctl.volume_percent(None))
        self.assertIsNone(castctl.volume_percent({}))
        self.assertIsNone(castctl.volume_percent({"volume_level": "nope"}))
        self.assertEqual(castctl.volume_percent({"volume_level": 0.5}), 50)
        self.assertEqual(castctl.volume_percent({"volume_level": 1.0}), 100)
        self.assertEqual(castctl.volume_percent({"volume_level": 75}), 75)
        self.assertEqual(castctl.volume_percent({"volume_level": 200}), 100)
        self.assertEqual(castctl.volume_percent({"volume_level": -10}), 0)

    def test_volume_muted(self):
        self.assertFalse(castctl.volume_muted(None))
        self.assertFalse(castctl.volume_muted({}))
        self.assertTrue(castctl.volume_muted({"volume_muted": True}))
        self.assertFalse(castctl.volume_muted({"volume_muted": False}))


class StreamerTests(unittest.TestCase):
    def test_default_trim_schedules_stalled_analysis_without_waiting_or_crossing_titles(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.mkv"
            second = Path(directory) / "second.mkv"
            first.write_bytes(b"one")
            second.write_bytes(b"two")
            started = threading.Event()
            release = threading.Event()

            def stalled_measure(path, *_args):
                started.set()
                release.wait(2)
                if path == str(first):
                    key = streamer._volume_cache_key(path, 60, 0)
                    with streamer._VOLUME_LOCK:
                        streamer._VOLUME_CACHE[key] = -30.0
                    return -30.0
                return None

            with mock.patch.object(streamer, "measure_mean_volume", side_effect=stalled_measure):
                self.assertEqual(streamer._cached_auto_trim_gain(str(first), "dialogue"), 0.0)
                self.assertTrue(started.wait(1))
                # Playback of another title is independent of the blocked worker.
                self.assertEqual(streamer._cached_auto_trim_gain(str(second), "dialogue"), 0.0)
                release.set()
                for _ in range(100):
                    with streamer._VOLUME_LOCK:
                        ready = streamer._volume_cache_key(str(first), 60, 0) in streamer._VOLUME_CACHE
                    if ready:
                        break
                    time.sleep(0.01)
                self.assertEqual(streamer._cached_auto_trim_gain(str(first), "dialogue"), 14.0)
                # The first title's late result never becomes the second title's gain.
                self.assertEqual(streamer._cached_auto_trim_gain(str(second), "dialogue"), 0.0)

    def test_audio_filters_original(self):
        self.assertEqual(streamer.audio_filters("original"), [])
        self.assertEqual(streamer.audio_filters("original", 10), [])

    def test_audio_filters_profiles(self):
        dialogue = streamer.audio_filters("dialogue")
        self.assertIn("mcompand=", dialogue[0])
        self.assertEqual(dialogue[0].count("|"), 2)          # three bands
        self.assertIn("alimiter=", dialogue[1])
        night = streamer.audio_filters("night")
        self.assertIn("mcompand=", night[0])
        self.assertIn("-32/", night[0])                       # stronger threshold than dialogue
        self.assertNotEqual(night[0], dialogue[0])
        self.assertEqual(streamer.audio_filters("unknown"), [])

    def test_audio_filters_prepends_gain(self):
        chain = streamer.audio_filters("dialogue", gain_db=6.0)
        self.assertTrue(chain[0].startswith("volume=6dB"))
        self.assertIn("mcompand=", chain[1])

    def test_effective_chain_original_skips_measurement(self):
        self.assertEqual(streamer.effective_chain("/anything.mp4", "original"), [])
        self.assertEqual(streamer.effective_chain("/anything.mp4", "original", 99), [])

    def test_effective_chain_applies_explicit_gain_before_compression(self):
        # Dialogue compression leaves ordinary levels alone; an explicit gain is
        # prepended so it feeds the compressor instead of lifting peaks afterwards.
        chain = streamer.effective_chain("/x.mp4", "dialogue", manual_gain_db=14.0)
        self.assertTrue(chain[0].startswith("volume=14dB"))
        self.assertIn("mcompand=", chain[1])
        self.assertIn("alimiter=", chain[-1])

    def test_pid_alive_tolerates_out_of_range_pid(self):
        self.assertFalse(streamer.pid_alive(2 ** 70))

    def test_atempo_filters_normal_is_identity(self):
        self.assertEqual(streamer.atempo_filters(1.0), [])
        self.assertEqual(streamer.atempo_filters(1.00), [])

    def test_atempo_filters_supported_range(self):
        self.assertEqual(streamer.atempo_filters(0.5), ["atempo=0.5"])
        self.assertEqual(streamer.atempo_filters(0.75), ["atempo=0.75"])
        self.assertEqual(streamer.atempo_filters(1.25), ["atempo=1.25"])
        self.assertEqual(streamer.atempo_filters(2.0), ["atempo=2"])

    def test_atempo_filters_chained_out_of_range(self):
        self.assertEqual(
            streamer.atempo_filters(4.0), ["atempo=2.0", "atempo=2"])
        self.assertEqual(
            streamer.atempo_filters(8.0), ["atempo=2.0", "atempo=2.0", "atempo=2"])
        self.assertEqual(
            streamer.atempo_filters(0.25), ["atempo=0.5", "atempo=0.5"])

    def test_filter_args_setpts_only(self):
        vf = streamer.Session()._filter_args(False, None, False, 1.5)
        self.assertEqual(vf, ["-vf", "setpts=PTS/1.5"])

    def test_filter_args_setpts_with_subtitles(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / "burned_subs.srt"
            staged.write_bytes(b"x")
            # Non-software + burned subs routes through hwdownload/hwupload.
            vf = streamer.Session()._filter_args(True, staged, False, 2.0)
        self.assertEqual(
            vf, ["-vf",
                 "hwdownload,format=nv12,subtitles=filename=burned_subs.srt,"
                 "setpts=PTS/2,hwupload"])

    def test_filter_args_software_chain(self):
        vf = streamer.Session()._filter_args(True, Path("subs.srt"), True, 0.5)
        self.assertEqual(
            vf, ["-vf", "subtitles=filename=subs.srt,setpts=PTS/0.5"])

    def test_session_state_speed_defaults_to_normal(self):
        state = streamer.SessionState(
            file="x.mp4", mode="transcode", offset=0.0, duration=100.0,
            device="TV", title="x")
        self.assertEqual(state.speed, 1.0)


    def test_direct_capable(self):
        m = streamer.MediaInfo(path=Path("movie.mp4"), vcodec="h264", acodec="aac",
                               pix_fmt="yuv420p")
        ok, reason = streamer._direct_capable(m)
        self.assertTrue(ok)
        self.assertIn("direct", reason.lower())

        m = streamer.MediaInfo(path=Path("movie.mkv"), vcodec="h264", acodec="aac")
        ok, _ = streamer._direct_capable(m)
        self.assertFalse(ok)

        m = streamer.MediaInfo(path=Path("movie.mp4"), vcodec="hevc", acodec="aac")
        ok, _ = streamer._direct_capable(m)
        self.assertFalse(ok)

        m = streamer.MediaInfo(path=Path("movie.mp4"), vcodec="h264", acodec="flac")
        ok, _ = streamer._direct_capable(m)
        self.assertFalse(ok)

    def test_find_subtitles(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "show.s01e01.mkv"
            video.write_bytes(b"x")
            (Path(tmp) / "show.s01e01.en.srt").write_bytes(b"subs")
            found = streamer.find_subtitles(video)
            self.assertIsNotNone(found)
            self.assertEqual(found.suffix, ".srt")
            self.assertEqual(streamer.find_subtitles(Path(tmp) / "nonexistent.mkv"), None)
            self.assertEqual(streamer.find_subtitles(video), found)

    def test_subtitle_discovery_only_stats_matching_names_and_stays_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            video = directory / "Film.mkv"
            preferred = directory / "Film.en.srt"
            preferred.write_bytes(b"subtitles")
            unrelated = [directory / f"Other{i}.srt" for i in range(2000)]
            unrelated += [directory / "Film2.srt", directory / "Film.mp4"]
            original_is_file = Path.is_file
            with mock.patch.object(Path, "iterdir", return_value=iter(unrelated + [preferred])) as scan, \
                 mock.patch.object(Path, "is_file", autospec=True,
                                   side_effect=original_is_file) as stat_file:
                self.assertEqual(streamer.find_subtitles(video), preferred.resolve())
                scan.assert_called_once_with()
                stat_file.assert_called_once_with(preferred)

            exact = directory / "Film.srt"
            exact.write_bytes(b"new subtitles")
            self.assertEqual(streamer.find_subtitles(video), exact.resolve())

    def test_pid_alive(self):
        self.assertFalse(streamer.pid_alive(None))
        self.assertFalse(streamer.pid_alive(0))
        self.assertFalse(streamer.pid_alive(-5))
        # Our own process is alive.
        import os
        self.assertTrue(streamer.pid_alive(os.getpid()))
        self.assertFalse(streamer.pid_alive(999999999))

    def test_pid_alive_never_calls_os_kill_on_windows(self):
        # os.kill(pid, 0) is TerminateProcess on Windows: probing a stale PID
        # must never signal it, so the Windows path must not reach os.kill.
        from unittest import mock
        with mock.patch.object(streamer, "_IS_WINDOWS", True), \
             mock.patch.object(streamer.os, "kill") as kill:
            streamer.pid_alive(4242)
        kill.assert_not_called()

    def test_media_info_properties(self):
        m = streamer.MediaInfo(path=Path("a.mp4"), width=1920, height=1080,
                               size=1536000, bitrate=8000000)
        self.assertEqual(m.resolution, "1920x1080")
        self.assertEqual(m.size_label, "1.5 MB")
        self.assertEqual(m.bitrate_label, "8.0 Mbps")

        m = streamer.MediaInfo(path=Path("a.mp4"))
        self.assertEqual(m.resolution, "unknown")
        self.assertEqual(m.size_label, "0 B")
        self.assertEqual(m.bitrate_label, "")


class AudioMonitorTests(unittest.TestCase):
    def test_db_normal(self):
        self.assertEqual(audio_monitor._db("-20.5"), -20.5)
        self.assertEqual(audio_monitor._db(0), 0.0)
        self.assertEqual(audio_monitor._db("-60"), -60.0)

    def test_db_clamps_to_floor(self):
        self.assertEqual(audio_monitor._db("-999"), audio_monitor.FLOOR_DB)
        self.assertEqual(audio_monitor._db("-70"), audio_monitor.FLOOR_DB)

    def test_db_special_values(self):
        self.assertEqual(audio_monitor._db("nan"), audio_monitor.FLOOR_DB)
        self.assertEqual(audio_monitor._db("-inf"), audio_monitor.FLOOR_DB)
        self.assertEqual(audio_monitor._db("inf"), 0.0)
        self.assertEqual(audio_monitor._db("garbage"), audio_monitor.FLOOR_DB)
        self.assertEqual(audio_monitor._db(None), audio_monitor.FLOOR_DB)

    def test_level_sample_gain(self):
        s = audio_monitor.LevelSample(in_rms=-30, out_rms=-20, in_peak=-10,
                                      out_peak=-5, in_l=-30, in_r=-32,
                                      out_l=-20, out_r=-22)
        self.assertEqual(s.gain_db, 10.0)


class ServerTests(unittest.TestCase):
    def test_public_resource_allowed(self):
        self.assertTrue(server.public_resource("/movie.m3u8"))
        self.assertTrue(server.public_resource("/segment-00000.ts"))
        self.assertTrue(server.public_resource("/segment-99999.ts"))

    def test_public_resource_rejected(self):
        for bad in ("/", "/session.json", "/ffmpeg.log", "/burned_subs.srt",
                    "/../session.json", "/%2e%2e/session.json", "/.hidden",
                    "/movie.m3u8/extra", "/segment-.ts", "/segment.ts",
                    "/playlist.m3u8", "/movie.M3U8"):
            self.assertFalse(server.public_resource(bad), bad)


class VersionTests(unittest.TestCase):
    def test_version_format(self):
        parts = version.__version__.split(".")
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[0], "2")
        self.assertTrue(parts[1].isdigit())
        self.assertTrue(parts[2].isdigit())


class CastctlSubprocessTests(unittest.TestCase):
    """Mocked subprocess tests for the catt command layer."""

    def setUp(self):
        # #1964: the helper-backoff and failure-note maps are module globals, so a
        # timed-out read in one test would back off the next read for the same
        # device. Reset them so each mocked test starts from a clean state.
        castctl._helper_backoff.clear()
        castctl._info_failures.clear()

    def _patched_run(self, returncode=0, stdout="", stderr="", exc=None):
        def fake_run(cmd, **kwargs):
            if exc is not None:
                raise exc
            return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
        @contextlib.contextmanager
        def patched():
            with mock.patch.object(castctl.subprocess, "run",
                                   side_effect=fake_run) as run:
                # Force the documented catt fallback: the passive mDNS path needs a
                # live stack and would otherwise short-circuit the mocked output.
                with mock.patch.object(castctl, "_passive_cast_scan",
                                       side_effect=RuntimeError("no mdns")):
                    yield run

        return patched()

    def test_command_success(self):
        with self._patched_run(returncode=0, stdout="ok"):
            ok, msg = castctl.command("TV", "play")
        self.assertTrue(ok)
        self.assertEqual(msg, "ok")

    def test_command_failure_uses_stderr(self):
        with self._patched_run(returncode=1, stderr="device busy"):
            ok, msg = castctl.command("TV", "stop")
        self.assertFalse(ok)
        self.assertEqual(msg, RECEIVER_FAILED)
        self.assertNotIn("device busy", msg)  # #461: no raw helper output

    def test_command_failure_uses_stdout_when_no_stderr(self):
        with self._patched_run(returncode=1, stdout="failed"):
            ok, msg = castctl.command("TV", "pause")
        self.assertFalse(ok)
        self.assertEqual(msg, RECEIVER_FAILED)
        self.assertNotEqual(msg, "failed")  # #461: no raw helper output

    def test_command_timeout(self):
        with self._patched_run(exc=subprocess.TimeoutExpired("catt", 12)):
            ok, msg = castctl.command("TV", "play")
        self.assertFalse(ok)
        self.assertIn("respond in time", msg)

    def test_command_oserror(self):
        with self._patched_run(exc=OSError("no such file")):
            ok, msg = castctl.command("TV", "play")
        self.assertFalse(ok)
        self.assertEqual(
            msg, "Could not start the Cast helper. Check the SmoothCast installation.")
        self.assertNotIn("no such file", msg)  # #461: no raw exception text

    def test_play_pause_stop_toggle(self):
        with self._patched_run(returncode=0, stdout="done"):
            self.assertEqual(castctl.play("TV"), (True, "done"))
            self.assertEqual(castctl.pause("TV"), (True, "done"))
            self.assertEqual(castctl.play_toggle("TV"), (True, "done"))
            self.assertEqual(castctl.stop("TV"), (True, "done"))

    def test_seek_clamps_and_rounds_to_int(self):
        with self._patched_run(returncode=0, stdout="") as _m:
            castctl.seek("TV", -5)
            castctl.seek("TV", 90.7)
        calls = _m.call_args_list
        self.assertEqual(calls[0].args[0][1:], ["-d", "TV", "seek", "0"])
        self.assertEqual(calls[1].args[0][1:], ["-d", "TV", "seek", "91"])

    def test_volume_clamps(self):
        with self._patched_run(returncode=0, stdout="") as _m:
            castctl.volume("TV", -10)
            castctl.volume("TV", 150)
        self.assertEqual(_m.call_args_list[0].args[0][1:], ["-d", "TV", "volume", "0"])
        self.assertEqual(_m.call_args_list[1].args[0][1:], ["-d", "TV", "volume", "100"])

    def test_set_muted(self):
        with self._patched_run(returncode=0, stdout="") as _m:
            castctl.set_muted("TV", True)
            castctl.set_muted("TV", False)
        self.assertEqual(_m.call_args_list[0].args[0][1:], ["-d", "TV", "volumemute", "true"])
        self.assertEqual(_m.call_args_list[1].args[0][1:], ["-d", "TV", "volumemute", "false"])

    def test_subs_on_off(self):
        with self._patched_run(returncode=0, stdout="") as _m:
            castctl.subs_on("TV")
            castctl.subs_off("TV")
        self.assertEqual(_m.call_args_list[0].args[0][1:], ["-d", "TV", "subs"])
        self.assertEqual(_m.call_args_list[1].args[0][1:], ["-d", "TV", "subs", "-n"])

    def test_scan_parses_devices(self):
        json_out = '{"Living Room TV": {"host": "1.2.3.4", "port": 8009, '
        json_out += '"model_name": "Chromecast", "manufacturer": "Google", "uuid": "abc"}}'
        with self._patched_run(returncode=0, stdout=json_out):
            devices = castctl.scan()
        self.assertEqual(len(devices), 1)
        d = devices[0]
        self.assertEqual(d.name, "Living Room TV")
        self.assertEqual(d.host, "1.2.3.4")
        self.assertEqual(d.port, 8009)
        self.assertEqual(d.model, "Chromecast")

    def test_scan_bad_json_raises(self):
        with self._patched_run(returncode=0, stdout="not json"):
            with self.assertRaises(castctl.CastError):
                castctl.scan()

    def test_info_returns_none_when_offline(self):
        with self._patched_run(returncode=1):
            self.assertIsNone(castctl.info("TV"))
        with self._patched_run(exc=subprocess.TimeoutExpired("catt", 8)):
            self.assertIsNone(castctl.info("TV"))

    def test_info_returns_payload(self):
        with self._patched_run(returncode=0, stdout='{"player_state": "PLAYING"}'):
            self.assertEqual(castctl.info("TV"), {"player_state": "PLAYING"})

    def test_device_dataclass(self):
        d = castctl.Device("TV", host="1.2.3.4", port=8009)
        self.assertEqual(d.name, "TV")
        self.assertEqual(d.host, "1.2.3.4")
        self.assertEqual(d.port, 8009)
        self.assertEqual(d.model, "")
        d2 = castctl.Device("X", "", 0, "M", "Manuf", "uuid-1")
        self.assertEqual(d2.uuid, "uuid-1")


if __name__ == "__main__":
    unittest.main()


class MultibandChainTests(unittest.TestCase):
    def test_ffmpeg_accepts_profiles(self):
        import shutil
        import subprocess
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        for profile in ("dialogue", "night"):
            chain = ",".join(streamer.audio_filters(profile, 3.0))
            done = subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=1:c=pink:a=0.05",
                 "-af", chain, "-f", "null", "-"], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_bands_are_gentle_and_slow(self):
        for profile in ("dialogue", "night"):
            for band in streamer.AUDIO_FILTERS[profile][0].split("'")[1].split(" | "):
                attack, release = (float(x) for x in band.split(" ", 1)[0].split(","))
                self.assertGreaterEqual(release, 0.15)        # no fast release pumping
                self.assertGreater(release, attack * 4)
