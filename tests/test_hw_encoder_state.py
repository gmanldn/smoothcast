"""Persisted VAAPI failure so launches skip the startup stall (issue #236)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cli
import hw_encoder_state as hw
import paths
import streamer
import media_tools

KEY = {"ffmpeg": "ffmpeg version 6.1", "device": "/dev/dri/renderD128",
       "driver": "i915", "kernel": "6.8.0"}


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "cache" / hw.STATE_NAME

    def test_round_trip_matches_only_the_identical_key(self):
        self.assertFalse(hw.is_known_bad(self.path, KEY))          # no record yet
        self.assertTrue(hw.record_failure(self.path, KEY, now=1000.0))
        self.assertTrue(hw.is_known_bad(self.path, KEY, now=1001.0))
        for field, value in (("ffmpeg", "ffmpeg version 7.0"), ("device", "/dev/dri/renderD129"),
                             ("driver", "amdgpu"), ("kernel", "6.9.0")):
            with self.subTest(changed=field):
                self.assertFalse(hw.is_known_bad(self.path, {**KEY, field: value}, now=1001.0))

    def test_record_expires_and_future_timestamps_are_rejected(self):
        now = self.fail_until_the_longest_wait()  # one failure alone is retried much sooner (#10715)
        self.assertTrue(hw.is_known_bad(self.path, KEY, now=now + hw.MAX_AGE_SECONDS))
        self.assertFalse(hw.is_known_bad(self.path, KEY, now=now + hw.MAX_AGE_SECONDS + 1))
        self.assertFalse(hw.is_known_bad(self.path, KEY, now=now - 1))  # clock went backwards

    def test_one_failure_is_retried_within_minutes_not_days(self):
        # #10715: one failed start switched hardware encoding off for 14 days, for every film.
        hw.record_failure(self.path, KEY, now=1000.0)
        self.assertTrue(hw.is_known_bad(self.path, KEY, now=1000.0 + 60))     # an immediate recast does not stall again
        self.assertFalse(hw.is_known_bad(self.path, KEY, now=1000.0 + 15 * 60))

    def test_a_chip_that_never_works_soon_costs_one_failed_start_a_day(self):
        # #236: a cast every hour for four weeks, and every hardware start fails.
        tried = []
        for hour in range(28 * 24):
            now = 1000.0 + hour * 3600
            if not hw.is_known_bad(self.path, KEY, now=now):
                tried.append(hour)
                hw.record_failure(self.path, KEY, now=now)
        self.assertLessEqual(len([t for t in tried if t < 24]), 3)            # settling in
        self.assertLessEqual(len([t for t in tried if t >= 24]), 27)          # then at most once a day

    def test_failures_far_apart_do_not_add_up(self):
        # Nothing tells this module that hardware worked in between, so age must clear the count.
        for month in range(6):
            now = 1000.0 + month * 30 * 24 * 3600
            hw.record_failure(self.path, KEY, now=now)
            self.assertFalse(hw.is_known_bad(self.path, KEY, now=now + 15 * 60))

    def test_two_casts_failing_in_the_same_moment_count_once(self):
        hw.record_failure(self.path, KEY, now=1000.0)
        hw.record_failure(self.path, KEY, now=1005.0)
        self.assertFalse(hw.is_known_bad(self.path, KEY, now=1005.0 + 15 * 60))

    def test_a_changed_setup_starts_counting_again(self):
        now = self.fail_until_the_longest_wait()
        newer = {**KEY, "ffmpeg": "ffmpeg version 7.0"}
        hw.record_failure(self.path, newer, now=now + 1)
        self.assertFalse(hw.is_known_bad(self.path, newer, now=now + 1 + 15 * 60))

    def test_a_record_written_before_the_count_existed_is_one_failure(self):
        self.path.parent.mkdir(parents=True)
        for extra in ({}, {"failures": "3"}, {"failures": True}, {"failures": 0}, {"failures": -4}):
            with self.subTest(extra=extra):
                self.path.write_text(json.dumps({"_schema": 1, "schema": 1, "key": KEY, "failed_at": 1000.0, **extra}))
                self.assertTrue(hw.is_known_bad(self.path, KEY, now=1060.0))
                self.assertFalse(hw.is_known_bad(self.path, KEY, now=1000.0 + 15 * 60))

    def test_a_count_beyond_the_last_step_keeps_the_longest_wait(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"_schema": 1, "schema": 1, "key": KEY, "failed_at": 1000.0, "failures": 10 ** 9}))
        self.assertTrue(hw.is_known_bad(self.path, KEY, now=1000.0 + hw.MAX_AGE_SECONDS))
        self.assertFalse(hw.is_known_bad(self.path, KEY, now=1000.0 + hw.MAX_AGE_SECONDS + 1))

    def test_unusable_earlier_times_start_a_new_count(self):
        self.path.parent.mkdir(parents=True)
        for stamp in ("yesterday", float("nan"), 9e12):                       # the last: a clock set back
            with self.subTest(stamp=stamp):
                self.path.write_text(json.dumps({"_schema": 1, "schema": 1, "key": KEY, "failed_at": stamp, "failures": 3}))
                self.assertTrue(hw.record_failure(self.path, KEY, now=1000.0))
                self.assertTrue(hw.is_known_bad(self.path, KEY, now=1060.0))
                self.assertFalse(hw.is_known_bad(self.path, KEY, now=1000.0 + 15 * 60))

    def fail_until_the_longest_wait(self):
        """Fail each retry as soon as it is allowed; returns the time of the last failure."""
        now = 1000.0
        for _ in range(20):
            hw.record_failure(self.path, KEY, now=now)
            if hw.is_known_bad(self.path, KEY, now=now + hw.MAX_AGE_SECONDS):
                return now
            while hw.is_known_bad(self.path, KEY, now=now):
                now += 60
        self.fail("repeated failures never reached the longest wait")

    def test_corrupt_foreign_or_unreadable_records_mean_not_known_bad(self):
        self.path.parent.mkdir(parents=True)
        for text in ("{not json", "[]", "null", "{}", json.dumps({"schema": 99, "key": KEY, "failed_at": 1}),
                     json.dumps({"schema": 1, "key": KEY, "failed_at": "yesterday"}),
                     json.dumps({"schema": 1, "key": KEY})):
            with self.subTest(text=text[:30]):
                self.path.write_text(text)
                self.assertFalse(hw.is_known_bad(self.path, KEY, now=2.0))

    def test_record_is_private_atomic_and_leaves_no_temp_file(self):
        hw.record_failure(self.path, KEY)
        if os.name == "posix":                      # Windows has no POSIX permission bits
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.suffix != ".lock"], [hw.STATE_NAME])

    def test_unwritable_location_reports_failure_without_raising(self):
        blocker = self.path.parent.parent / "file"
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_text("x")
        self.assertFalse(hw.record_failure(blocker / "sub" / hw.STATE_NAME, KEY))

    def test_clear_removes_the_record_once(self):
        hw.record_failure(self.path, KEY)
        self.assertTrue(hw.clear(self.path))
        self.assertFalse(hw.clear(self.path))
        self.assertFalse(hw.is_known_bad(self.path, KEY))

    def test_ffmpeg_identity_changes_when_the_binary_is_replaced_and_spawns_nothing(self):
        with tempfile.TemporaryDirectory() as work:
            binary = Path(work) / "ffmpeg"
            binary.write_bytes(b"v1")
            with mock.patch.object(media_tools.shutil, "which", return_value=str(binary)), \
                 mock.patch("subprocess.Popen", side_effect=AssertionError("must not spawn")):
                first = hw.ffmpeg_identity()
                binary.write_bytes(b"version two")        # upgrade: new size
                second = hw.ffmpeg_identity()
        self.assertNotEqual(first, second)
        self.assertIn(str(binary.resolve()), first)

    def test_ffmpeg_identity_handles_a_missing_or_vanished_binary(self):
        with mock.patch.object(media_tools.shutil, "which", return_value=None):
            self.assertEqual(hw.ffmpeg_identity(), "missing")
        with mock.patch.object(media_tools.shutil, "which", return_value="/gone/ffmpeg"):
            self.assertEqual(hw.ffmpeg_identity(), "unknown")

    def test_driver_lookup_is_safe_without_sysfs(self):
        self.assertEqual(hw.drm_driver("/dev/dri/does-not-exist"), "")

    def test_reprobe_command_clears_the_record_and_runs_without_gtk(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            hw.record_failure(root / hw.STATE_NAME, KEY)
            with mock.patch.object(paths, "hls_cache_dir", return_value=root), \
                 mock.patch.dict(sys.modules, {"streamer": None}), \
                 mock.patch.object(sys, "argv", ["smoothcast", "--reprobe-encoder"]):
                self.assertEqual(cli.main(), 0)
            self.assertFalse((root / hw.STATE_NAME).exists())
            self.assertNotIn("gi", sys.modules.get("cli", object()).__dict__)


class StartupBehaviourTests(unittest.TestCase):
    """Drive the real start_transcode with a mocked ffmpeg/catt, as the retry test does."""

    def run_start(self, root: Path, waits: list[bool], *, record=False, exit_code=None, **film):
        """*exit_code* is what every encoder reports, or a tuple with one value per attempt."""
        movie = root / "movie.mp4"
        if not movie.exists():  # a second start in the same folder casts the same film
            movie.write_bytes(b"x")
        media = streamer.MediaInfo(path=movie, duration=120.0, **film)
        session = streamer.Session()
        session.used_software_fallback = False   # as on a Linux host
        codes = exit_code if isinstance(exit_code, tuple) else (exit_code,) * len(waits)
        procs = [mock.MagicMock(pid=4242 + n) for n in range(len(codes))]
        for proc, code in zip(procs, codes):
            proc.poll.return_value = code
        encoders = iter(procs)
        caster = mock.MagicMock(pid=4300)   # the program that sends the LOAD to the TV
        caster.poll.return_value = None

        def launch(args, **_kwargs):
            return next(encoders) if "hls" in args else caster
        if record:
            hw.record_failure(root / hw.STATE_NAME, KEY)
        with mock.patch.object(streamer, "ROOT", root), \
             mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
             mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
             mock.patch.object(streamer, "host_ip", return_value="192.168.1.23"), \
             mock.patch.object(hw, "current_key", return_value=KEY), \
             mock.patch.object(session, "_start_server"), \
             mock.patch.object(session, "_wait_for_segments", side_effect=waits) as wait, \
             mock.patch.object(streamer, "_terminate"), \
             mock.patch.object(streamer, "_save_session"), \
             mock.patch.object(streamer.time, "sleep"), \
             mock.patch.object(session, "_await_receiver"), \
             mock.patch.object(streamer.subprocess, "Popen", side_effect=launch) as popen:
            try:
                session.start_transcode(
                    media, 0.0, device="TV", device_ip="192.168.1.42", quality="balanced",
                    audio_profile="original", subs_file=None, burn_subs=False, title="Film")
                error = None
            except streamer.StreamError as exc:
                error = exc
        return session, popen, wait, error

    def test_known_bad_vaapi_is_skipped_so_there_is_no_15_second_stall(self):
        with tempfile.TemporaryDirectory() as work:
            session, popen, wait, error = self.run_start(Path(work), [True], record=True)
        self.assertIsNone(error)
        first = popen.call_args_list[0].args[0]
        self.assertNotIn("-hwaccel", first)
        self.assertIn("libx264", first)
        self.assertEqual([c.args[0] for c in wait.call_args_list], [30])  # never the 15 s hardware wait
        self.assertTrue(session.used_software_fallback)

    def test_first_stall_then_software_success_persists_the_failure(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            session, popen, wait, error = self.run_start(root, [False, True])
            self.assertIsNone(error)
            self.assertEqual([c.args[0] for c in wait.call_args_list], [15, 30])
            self.assertTrue(hw.is_known_bad(root / hw.STATE_NAME, KEY))
        self.assertFalse(session._vaapi_stalled)

    def test_stall_on_an_arriving_upload_does_not_blame_the_gpu(self):
        # #2347: an early cast reads a still-arriving upload over loopback; a
        # starved input stalls any encoder, so VAAPI must stay enabled.
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            with mock.patch.object(streamer.growing_http, "input_for",
                                   return_value="http://127.0.0.1:1/arriving"):
                session, popen, wait, error = self.run_start(root, [False, True])
            self.assertIsNone(error)
            self.assertEqual([c.args[0] for c in wait.call_args_list], [15, 30])
            self.assertIn("http://127.0.0.1:1/arriving", popen.call_args_list[0].args[0])
            self.assertFalse(hw.is_known_bad(root / hw.STATE_NAME, KEY))
        self.assertTrue(session.used_software_fallback)

    def test_software_failure_too_does_not_blame_the_gpu(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            session, popen, wait, error = self.run_start(root, [False, False])
            self.assertIsNotNone(error)   # the source is the problem
            self.assertFalse((root / hw.STATE_NAME).exists())

    def test_an_encoder_that_stops_by_itself_does_not_blame_the_chip(self):
        # #10715: an old .avi the chip cannot decode ended the start after 1.7 s, and
        # hardware was then off for every other film.
        with tempfile.TemporaryDirectory() as work, \
             mock.patch.object(streamer.Session, "_end_attempt") as ended:
            root = Path(work)
            session, popen, wait, error = self.run_start(root, [False, True], exit_code=218)
            self.assertIsNone(error)
            self.assert_chip_only_encodes(popen.call_args_list[1].args[0])
            self.assertFalse((root / hw.STATE_NAME).exists())
            outcome, reason = ended.call_args_list[0].args
            self.assertEqual(outcome, "failed-retry-software-decode")
            self.assertIn("stopped with code 218", reason)
            self.assertNotIn("no media segments within", reason)
            # A seek is a new session: the same film starts at the step that worked ...
            session, popen, wait, error = self.run_start(root, [True])
            self.assert_chip_only_encodes(popen.call_args_list[0].args[0])
            self.assertIn("software decode, hardware encode", session._hardware_fallback_reason)
        with tempfile.TemporaryDirectory() as work:   # ... and another film uses the chip
            session, popen, wait, error = self.run_start(Path(work), [True])
            self.assertIn("-hwaccel", popen.call_args_list[0].args[0])

    def test_an_encoder_that_stops_on_an_arriving_upload_blames_neither_chip_nor_film(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            with mock.patch.object(streamer.growing_http, "input_for",
                                   return_value="http://127.0.0.1:1/arriving"):
                session, popen, wait, error = self.run_start(root, [False, True], exit_code=1)
            self.assertIsNone(error)
            self.assertFalse((root / hw.STATE_NAME).exists())
            self.assertIn("libx264", popen.call_args_list[1].args[0])
            self.assertFalse(hw.film_refused(root / "movie.mp4"))
            self.assertFalse(hw.decoder_refused(root / "movie.mp4"))

    def test_a_copied_picture_says_nothing_about_the_chip(self):
        # With SMOOTHCAST_HLS_COPY=1 plain H.264 is not converted, so the chip is never used.
        for exit_code in (None, 1):
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as work, \
                 mock.patch.dict(streamer.os.environ, {"SMOOTHCAST_HLS_COPY": "1"}), \
                 mock.patch.object(streamer.hls_copy_plan, "video_copy_reason", return_value=""):
                root = Path(work)
                session, popen, wait, error = self.run_start(root, [False, True], exit_code=exit_code)
                self.assertIsNone(error)
                self.assertTrue(session.video_copied)
                self.assertFalse((root / hw.STATE_NAME).exists())
                self.assertFalse(hw.film_refused(root / "movie.mp4"))
                self.assertFalse(hw.decoder_refused(root / "movie.mp4"))

    def assert_chip_only_encodes(self, argv):
        self.assertIn("h264_vaapi", argv)
        self.assertNotIn("-hwaccel", argv)
        self.assertLess(argv.index("-vaapi_device"), argv.index("-i"))
        self.assertTrue(argv[argv.index("-vf") + 1].endswith("format=nv12,hwupload"))
        self.assertNotIn("hwdownload", argv[argv.index("-vf") + 1])

    def test_a_film_the_chip_can_neither_read_nor_write_ends_in_software(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            session, popen, wait, error = self.run_start(root, [False, False, True], exit_code=(218, 1, None))
            self.assertIsNone(error)
            commands = [call.args[0] for call in popen.call_args_list]
            self.assertIn("-hwaccel", commands[0])
            self.assert_chip_only_encodes(commands[1])
            self.assertIn("libx264", commands[2])
            self.assertTrue(session.used_software_fallback)
            self.assertFalse((root / hw.STATE_NAME).exists())
            session, popen, wait, error = self.run_start(root, [True])   # a seek skips both steps
            self.assertIn("libx264", popen.call_args_list[0].args[0])
            self.assertIn("this film", session._hardware_fallback_reason)

    def test_silence_while_the_processor_reads_is_not_held_against_the_chip(self):
        # A slow processor can need longer than the window, for example after a seek.
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            session, popen, wait, error = self.run_start(root, [False, False, True], exit_code=(218, None, None))
            self.assertIsNone(error)
            self.assertIn("libx264", popen.call_args_list[2].args[0])
            self.assertEqual([c.args[0] for c in wait.call_args_list], [15, 15, 30])
            self.assertFalse((root / hw.STATE_NAME).exists())
            self.assertTrue(hw.film_refused(root / "movie.mp4"))   # no second wait for this film

    def test_a_hang_goes_straight_to_software(self):
        with tempfile.TemporaryDirectory() as work:
            session, popen, wait, error = self.run_start(Path(work), [False, True])
            self.assertEqual(len([c for c in popen.call_args_list if "hls" in c.args[0]]), 2)
            self.assertIn("libx264", popen.call_args_list[1].args[0])

    def test_a_chip_that_encodes_again_clears_its_record_and_the_session_flag(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            hw.record_failure(root / hw.STATE_NAME, KEY, now=time.time() - hw.RETRY_AFTER[0] - 5)
            session, popen, wait, error = self.run_start(root, [False, True], exit_code=(218, None))
            self.assertIsNone(error)
            self.assertFalse((root / hw.STATE_NAME).exists())
            self.assertFalse(session.used_software_fallback)
            self.assertFalse(session._software_decode)

    def test_a_failed_film_leaves_no_flag_for_the_next_one(self):
        with tempfile.TemporaryDirectory() as work:
            # The second attempt itself breaks off, as a cancel or a server failure does.
            session, popen, wait, error = self.run_start(
                Path(work), [False, streamer.StreamError("cancelled")], exit_code=1)
            self.assertIsNotNone(error)
            self.assertFalse(session._software_decode)
            for exit_code in (None, 1):   # every attempt fails, by a hang or by an exit
                session, popen, wait, error = self.run_start(Path(work), [False, False, False], exit_code=exit_code)
                self.assertIsNotNone(error)
                self.assertFalse(session._software_decode or session._vaapi_stalled or session._vaapi_refused_film)

    def test_filters_when_the_processor_reads_and_the_chip_encodes(self):
        def chain(**options):
            speed = options.pop("speed", 1.0)
            return streamer.Session()._filter_args(
                options.pop("burn_subs", False), options.pop("staged", None), False, speed,
                options.pop("rotation", 0), software_decode=True, **options)
        upload = "format=nv12,hwupload"
        self.assertEqual(chain(video_size=(640, 480)), ["-vf", upload])
        self.assertEqual(chain(video_size=(1920, 1080), ten_bit=True), ["-vf", upload])
        self.assertEqual(chain(video_size=(641, 479)),
                         ["-vf", "scale=w=trunc(iw/2)*2:h=trunc(ih/2)*2," + upload])
        self.assertEqual(chain(video_size=(640, 480), speed=1.5), ["-vf", "setpts=PTS/1.5," + upload])
        rotated = chain(video_size=(1280, 720), rotation=90)[1]
        self.assertTrue(rotated.startswith("transpose=") and rotated.endswith("," + upload))
        captions = chain(video_size=(640, 480), burn_subs=True, staged=Path("captions.srt"))[1]
        self.assertIn("subtitles=filename=captions.srt", captions)
        self.assertTrue(captions.endswith("," + upload))

    def test_a_film_no_encoder_can_read_is_not_held_against_the_chip(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            session, popen, wait, error = self.run_start(root, [False, False, False], exit_code=1)
            self.assertIsNotNone(error)
            session, popen, wait, error = self.run_start(root, [True])
            self.assertIn("-hwaccel", popen.call_args_list[0].args[0])

    def test_a_hardware_start_that_works_clears_earlier_failures(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            hw.record_failure(root / hw.STATE_NAME, KEY, now=time.time() - hw.RETRY_AFTER[0] - 5)
            session, popen, wait, error = self.run_start(root, [True])
            self.assertIn("-hwaccel", popen.call_args_list[0].args[0])
            self.assertFalse((root / hw.STATE_NAME).exists())

    def test_a_software_start_keeps_the_record(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            self.run_start(root, [True], record=True)
            self.assertTrue(hw.is_known_bad(root / hw.STATE_NAME, KEY))

    def test_changed_environment_probes_hardware_again(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            hw.record_failure(root / hw.STATE_NAME, {**KEY, "ffmpeg": "ffmpeg version 5.0"})
            session, popen, wait, error = self.run_start(root, [True])
        self.assertIn("-hwaccel", popen.call_args_list[0].args[0])
        self.assertEqual([c.args[0] for c in wait.call_args_list], [15])

    def test_successful_hardware_start_records_nothing(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            self.run_start(root, [True])
            self.assertFalse((root / hw.STATE_NAME).exists())


if __name__ == "__main__":
    unittest.main()


def test_corrupt_record_is_quarantined_and_not_known_bad(tmp_path):
    import hw_encoder_state as hs
    path = tmp_path / hs.STATE_NAME
    path.write_text("{not json", encoding="utf-8")
    assert hs.is_known_bad(path, {"device": "x"}) is False
    assert not path.exists() and any(p.name != hs.STATE_NAME for p in tmp_path.iterdir())
    assert hs.record_failure(path, {"device": "x"}) is True
    assert hs.is_known_bad(path, {"device": "x"}) is True
