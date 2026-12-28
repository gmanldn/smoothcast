"""ffprobe() must report every failure as a StreamError, never leak subprocess
or JSON exceptions to its callers (issue #234).

Callers rely on StreamError text: cast attempts surface it through
``_cast_failed``/``toast``/``_console`` in ``cast_session.py``, and queue
duration probes deliberately degrade a failing item to a zero duration in
``queue_metadata.inspect``.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import media_probe_runner
import streamer
import failure_boundary

MEDIA = pathlib.Path("/films/a.mkv")


def completed(stdout: str, returncode: int = 0):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr="")


class FfprobeErrorTests(unittest.TestCase):
    def probe(self, **run_kwargs) -> streamer.StreamError:
        with mock.patch.object(media_probe_runner, "_ffprobe_cancellable", **run_kwargs):
            with self.assertRaises(streamer.StreamError) as caught:
                streamer.ffprobe(MEDIA)
        return caught.exception

    def test_missing_binary_is_reported(self):
        error = self.probe(side_effect=FileNotFoundError())
        self.assertIn("not installed or not on PATH", str(error))
        self.assertIsInstance(error.__cause__, FileNotFoundError)

    def test_timeout_is_reported(self):
        error = self.probe(side_effect=subprocess.TimeoutExpired("ffprobe", 30))
        self.assertIn("timed out while reading this file", str(error))
        self.assertIsInstance(error.__cause__, subprocess.TimeoutExpired)

    def test_spawn_failure_is_reported(self):
        error = self.probe(side_effect=OSError("Exec format error"))
        self.assertIn("could not be started", str(error))
        self.assertIn("Exec format error", str(error))

    def test_non_zero_exit_is_reported(self):
        error = self.probe(return_value=completed("", returncode=1))
        self.assertEqual(str(error), "ffprobe could not read this file")

    def test_unreadable_json_is_reported(self):
        error = self.probe(return_value=completed("not json at all"))
        self.assertIn("unusable data for this file", str(error))
        self.assertIsInstance(error.__cause__, ValueError)

    def test_non_object_json_is_reported(self):
        error = self.probe(return_value=completed("[]"))
        self.assertIn("unusable data for this file", str(error))

    def test_each_failure_mode_has_its_own_message(self):
        messages = {
            str(self.probe(side_effect=FileNotFoundError())),
            str(self.probe(side_effect=subprocess.TimeoutExpired("ffprobe", 30))),
            str(self.probe(return_value=completed("not json"))),
            str(self.probe(return_value=completed("", returncode=1))),
        }
        self.assertEqual(len(messages), 4)

    def test_valid_metadata_is_still_parsed(self):
        payload = json.dumps({
            "format": {"duration": "12.5", "bit_rate": "1500000"},
            "streams": [{
                "index": 0, "codec_type": "video", "codec_name": "h264",
                "profile": "High", "width": 1920, "height": 1080,
                "disposition": {"attached_pic": 0},
            }],
        })
        with mock.patch.object(media_probe_runner, "_ffprobe_cancellable",
                               return_value=completed(payload)):
            media = streamer.ffprobe(MEDIA)
        self.assertEqual(media.duration, 12.5)
        self.assertEqual(media.bitrate, 1500000)
        self.assertEqual(media.vcodec, "h264")

    def test_cancellable_probe_stops_its_child_promptly(self):
        cancel = threading.Event()
        timer = threading.Timer(0.15, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(streamer.StreamError) as caught:
                streamer._ffprobe_cancellable(
                    [sys.executable, "-c", "import time; time.sleep(60)"], cancel,
                )
        finally:
            timer.cancel()
        self.assertIn("prewarm cancelled", str(caught.exception))
        self.assertLess(time.monotonic() - started, 30)  # hang guard only

    def test_cancellable_probe_enforces_its_timeout(self):
        started = time.monotonic()
        with self.assertRaises(streamer.StreamError) as caught:
            streamer._ffprobe_cancellable(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                threading.Event(), timeout=0.1,
            )
        self.assertIn("timed out", str(caught.exception))
        self.assertLess(time.monotonic() - started, 30)  # hang guard only

    def _spawn_recorder(self, cancel_after_spawn=None):
        real = subprocess.Popen
        spawned = []

        def popen(*args, **kwargs):
            proc = real(*args, **kwargs)
            spawned.append(proc)
            if cancel_after_spawn is not None:
                cancel_after_spawn.set()
            return proc

        return spawned, popen

    def test_cancellation_at_probe_completion_discards_metadata(self):
        cancel = threading.Event()
        spawned, popen = self._spawn_recorder(cancel)
        with mock.patch.object(media_probe_runner.subprocess, "Popen", popen):
            with self.assertRaisesRegex(streamer.StreamError, "prewarm cancelled"):
                streamer._ffprobe_cancellable(
                    [sys.executable, "-c", "print('{}')"], cancel)
        self.assertIsNotNone(spawned[0].poll())  # reaped, nothing left running

    def test_cancelled_probe_escalates_and_reaps_before_next_probe(self):
        cancel = threading.Event()
        spawned, popen = self._spawn_recorder()
        timer = threading.Timer(0.15, cancel.set)
        timer.start()
        try:
            with mock.patch.object(media_probe_runner.subprocess, "Popen", popen):
                with self.assertRaisesRegex(streamer.StreamError, "prewarm cancelled"):
                    streamer._ffprobe_cancellable(
                        [sys.executable, "-c", "import time; time.sleep(60)"], cancel)
                self.assertIsNotNone(spawned[0].poll())  # killed and reaped
                result = streamer._ffprobe_cancellable(
                    [sys.executable, "-c", "print('{}')"], threading.Event())
        finally:
            timer.cancel()
        self.assertEqual(result.stdout.strip(), "{}")

    def test_cover_art_only_file_still_reports_its_own_error(self):
        payload = json.dumps({
            "format": {"duration": "0"},
            "streams": [{
                "index": 0, "codec_type": "video", "codec_name": "mjpeg",
                "disposition": {"attached_pic": 1},
            }],
        })
        error = self.probe(return_value=completed(payload))
        self.assertIn("No motion-video stream", str(error))
        failure = failure_boundary.describe(error)
        self.assertEqual(failure.code, "media.no_playable_stream")
        self.assertEqual(failure.message, streamer.errors.CATALOGUE[
            "media.no_playable_stream"].message)


if __name__ == "__main__":
    unittest.main()
