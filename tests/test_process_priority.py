"""Encoder priority (issue #247): launch arguments, opt-out, never raising."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import process_priority as pp


class EnabledTests(unittest.TestCase):
    def _cfg(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / "config.json"
        if text is not None:
            path.write_text(text)
        return path

    def test_default_on_when_missing_or_unreadable(self):
        self.assertTrue(pp.enabled(self._cfg(None)))
        self.assertTrue(pp.enabled(self._cfg("{not json")))
        self.assertTrue(pp.enabled(self._cfg("[]")))

    def test_only_explicit_false_opts_out(self):
        self.assertFalse(pp.enabled(self._cfg(json.dumps({pp.SETTING: False}))))
        for value in (True, 0, "false", None):
            self.assertTrue(pp.enabled(self._cfg(json.dumps({pp.SETTING: value}))), value)


class LaunchTests(unittest.TestCase):
    def test_windows_gets_below_normal_class(self):
        self.assertEqual(pp.launch_kwargs(True, platform="win32"),
                         {"creationflags": 0x4000})
        self.assertEqual(pp.launch_kwargs(False, platform="win32"), {})

    def test_posix_has_no_spawn_kwargs(self):
        self.assertEqual(pp.launch_kwargs(True, platform="linux"), {})
        self.assertEqual(pp.launch_kwargs(True, platform="darwin"), {})

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_lower_sets_nice_on_posix_only_when_enabled(self):
        proc = mock.Mock(pid=4242)
        with mock.patch("os.setpriority") as sp:
            self.assertTrue(pp.lower(proc, True, platform="linux"))
            sp.assert_called_once_with(os.PRIO_PROCESS, 4242, pp.NICE_VALUE)
        with mock.patch("os.setpriority") as sp:
            self.assertFalse(pp.lower(proc, False, platform="linux"))
            self.assertFalse(pp.lower(proc, True, platform="win32"))
            sp.assert_not_called()

    @unittest.skipUnless(hasattr(os, "setpriority"), "POSIX only")
    def test_lower_swallows_failures(self):
        with mock.patch("os.setpriority", side_effect=PermissionError):
            self.assertFalse(pp.lower(mock.Mock(pid=1), True, platform="linux"))
        self.assertFalse(pp.lower(mock.Mock(pid=None), True, platform="linux"))


@unittest.skipUnless(hasattr(os, "nice"), "POSIX only")
class YieldCurrentProcessTests(unittest.TestCase):
    """#2396: every pytest run lowers itself; only ever lowers, never raises."""

    def test_lowers_to_target_and_requests_idle_io_on_linux(self):
        run = mock.Mock()
        with mock.patch("os.getpriority", return_value=0), mock.patch("os.nice") as nice, \
                mock.patch("shutil.which", return_value="/usr/bin/ionice"):
            self.assertTrue(pp.yield_current_process(platform="linux", run=run))
        nice.assert_called_once_with(pp.TEST_NICE_VALUE)
        self.assertEqual(run.call_args.args[0][:3], ["/usr/bin/ionice", "-c", "3"])

    def test_never_raises_priority_and_skips_io_off_linux(self):
        run = mock.Mock()
        with mock.patch("os.getpriority", return_value=19), mock.patch("os.nice") as nice:
            self.assertTrue(pp.yield_current_process(platform="darwin", run=run))
        nice.assert_not_called()
        run.assert_not_called()

    def test_failures_are_swallowed_and_windows_is_untouched(self):
        with mock.patch("os.getpriority", side_effect=PermissionError):
            self.assertFalse(pp.yield_current_process(platform="linux", run=mock.Mock()))
        run = mock.Mock(side_effect=OSError)
        with mock.patch("os.getpriority", return_value=0), mock.patch("os.nice"), \
                mock.patch("shutil.which", return_value="/usr/bin/ionice"):
            self.assertTrue(pp.yield_current_process(platform="linux", run=run))
        with mock.patch("os.nice") as nice:
            self.assertFalse(pp.yield_current_process(platform="win32"))
        nice.assert_not_called()

    def test_conftest_lowered_this_test_run_unless_opted_out(self):
        if os.environ.get("PYTEST_XDIST_WORKER") or \
                os.environ.get("SMOOTHCAST_TEST_PRIORITY", "").strip().lower() == "normal":
            self.skipTest("conftest leaves priority alone here")
        self.assertGreaterEqual(os.getpriority(os.PRIO_PROCESS, 0), pp.TEST_NICE_VALUE)


class WiringTests(unittest.TestCase):
    def test_setting_default_and_validation(self):
        import config_control
        from test_config_control import real_defaults  # source parse: no GTK
        defaults = real_defaults()
        self.assertIs(defaults["lower_ffmpeg_priority"], True)
        cfg = config_control.sanitise_config({"lower_ffmpeg_priority": False}, defaults)
        self.assertIs(cfg["lower_ffmpeg_priority"], False)
        cfg = config_control.sanitise_config({"lower_ffmpeg_priority": "no"}, defaults)
        self.assertIs(cfg["lower_ffmpeg_priority"], True)

    def test_live_encoder_launch_goes_through_the_helper(self):
        import streamer
        source = Path(tempfile.mkdtemp(prefix="pp-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(source, ignore_errors=True))
        (source / "film.mkv").write_bytes(b"x")
        info = streamer.MediaInfo(path=source / "film.mkv", duration=60, vcodec="h264",
                                  acodec="aac", pix_fmt="yuv420p", width=1280, height=720, fps=24)
        session = streamer.Session()
        proc = mock.MagicMock(pid=4321)
        proc.poll.return_value = None
        with mock.patch.object(streamer, "ROOT", source), \
             mock.patch.object(streamer, "FFMPEG_LOG", source / "ffmpeg.log"), \
             mock.patch.object(streamer, "PROGRESS_FILE", source / "progress.log"), \
             mock.patch.object(streamer, "host_ip", return_value="192.168.1.9"), \
             mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
             mock.patch.object(session, "_start_server"), \
             mock.patch.object(session, "_wait_for_segments", return_value=True), \
             mock.patch.object(streamer, "_save_session"), \
             mock.patch.object(streamer.time, "sleep"), \
             mock.patch.object(session, "_await_receiver"), \
             mock.patch.object(pp, "launch_kwargs", return_value={"marker": 1}) as launch, \
             mock.patch.object(pp, "lower") as lower, \
             mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
            session.start_transcode(info, 0.0, device="TV", quality="balanced",
                                    audio_profile="original", subs_file=None,
                                    burn_subs=False, title="Film")
        launch.assert_called_once()
        self.assertEqual(popen.call_args_list[0].kwargs.get("marker"), 1)
        lower.assert_called_once()
        self.assertIs(lower.call_args.args[0], proc)

    def test_dlna_conversion_launch_goes_through_the_helper(self):
        import dlna
        import streamer
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        src = Path(d.name) / "film.mkv"
        src.write_bytes(b"x")
        info = streamer.MediaInfo(path=src, vcodec="h264", acodec="aac", pix_fmt="yuv420p",
                                  width=1280, height=720, fps=24, duration=85)

        def make_file(args, **_kw):
            Path(args[-1]).write_bytes(b"mp4")
            proc = mock.MagicMock()
            proc.poll.return_value = 0
            proc.returncode = 0
            return proc

        with mock.patch.object(pp, "launch_kwargs", return_value={}) as launch, \
             mock.patch.object(pp, "lower") as lower, \
             mock.patch.object(dlna.subprocess, "Popen", side_effect=make_file):
            dlna.prepare_mp4(info, Path(d.name) / "out" / "movie.mp4")
        launch.assert_called_once()
        lower.assert_called_once()


if __name__ == "__main__":
    unittest.main()
