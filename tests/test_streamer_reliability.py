"""Regression tests for safe stream-server startup and stale PID handling."""
from dataclasses import replace
from pathlib import Path
import os
import sys
import threading
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import progress_model
import errors
import failure_boundary
import pytest
import streamer


class StreamerReliabilityTests(unittest.TestCase):
    def test_ffmpeg_log_tail_reads_only_a_bounded_suffix_of_a_sparse_log(self):
        limit = 64 * 1024
        with TemporaryDirectory() as work:
            path = Path(work) / "ffmpeg.log"
            with path.open("wb") as handle:
                handle.seek(64 * 1024 * 1024, os.SEEK_SET)
                handle.write("\n first \nsecond\n third\nfourth\nfünf\n".encode())

            read_lengths = []
            real_open = Path.open

            def instrumented_open(file, *args, **kwargs):
                handle = real_open(file, *args, **kwargs)
                read = handle.read
                # Session() may read ambient config (configured_hls_port); only
                # measure the bounded suffix read of the log itself so suite
                # order cannot add unrelated reads to the assertion.
                tracked = os.fspath(file) == os.fspath(path)

                def measure(size=-1):
                    data = read(size)
                    if tracked:
                        read_lengths.append(len(data))
                    return data

                handle.read = measure
                return handle

            with (
                mock.patch.object(streamer, "FFMPEG_LOG", path),
                mock.patch.object(Path, "open", autospec=True, side_effect=instrumented_open),
            ):
                self.assertEqual(streamer.Session().log_tail(), "first second third fourth fünf")
            self.assertEqual(read_lengths, [limit])

    def test_ffmpeg_log_tail_handles_missing_empty_and_split_utf8(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "ffmpeg.log"
            with mock.patch.object(streamer, "FFMPEG_LOG", path):
                session = streamer.Session()
                self.assertEqual(session.log_tail(), "")
                path.write_bytes(b"")
                self.assertEqual(session.log_tail(), "")
                # The byte limit falls inside the opening multibyte character
                # of a single, very long unterminated line.
                suffix = "x" * (64 * 1024 - 2)
                path.write_bytes(("€" + suffix).encode())
                tail = session.log_tail()
                self.assertEqual(tail, "��" + suffix)

    def test_stalled_vaapi_encoder_falls_back_even_if_process_is_alive(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = Path(work)
            media = streamer.MediaInfo(path=root / "movie.mp4", duration=120.0)
            session = streamer.Session()
            session.used_software_fallback = False   # a VAAPI-capable (Linux) host
            proc = mock.MagicMock()
            proc.pid = 12345
            proc.poll.return_value = None  # Hardware encoder hangs, never exits.
            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(streamer, "host_ip", return_value="192.168.1.23"), \
                 mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
                 mock.patch.object(session, "_start_server"), \
                 mock.patch.object(session, "_wait_for_segments", side_effect=[False, True]) as wait, \
                 mock.patch.object(streamer, "_terminate") as terminate, \
                 mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep"), \
                 mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
                session.start_transcode(
                    media, 45.0, device="TV", device_ip="192.168.1.42",
                    quality="balanced", audio_profile="original",
                    subs_file=None, burn_subs=False, title="Film",
                    speed=1.5, rotation=90,
                )
            self.assertTrue(session.used_software_fallback)
            self.assertEqual([call.args[0] for call in wait.call_args_list], [15, 30])
            terminate.assert_called_once_with(proc)
            self.assertEqual(popen.call_count, 3)  # VAAPI, libx264, catt.
            first_args, second_args = (call.args[0] for call in popen.call_args_list[:2])
            self.assertIn("-hwaccel", first_args)
            self.assertNotIn("-hwaccel", second_args)
            self.assertIn("libx264", second_args)
            # Fallback is not allowed to silently revert user's transforms.
            self.assertIn("-readrate", second_args)
            self.assertEqual(second_args[second_args.index("-readrate") + 1], "1.5")
            self.assertIn("setpts=PTS/1.5", ",".join(second_args))
            self.assertIn("transpose=1", ",".join(second_args))
            self.assertIn("atempo=1.5", ",".join(second_args))
            self.assertEqual(second_args[second_args.index("-hls_time") + 1], "2")
            self.assertEqual(second_args[second_args.index("-hls_list_size") + 1], "24")
            self.assertIn("delete_segments", second_args[second_args.index("-hls_flags") + 1])
            self.assertLess(streamer.HLS_PAUSE_RESTART_AFTER,
                            streamer.HLS_SEGMENT_SECONDS * streamer.HLS_PLAYLIST_SEGMENTS)
            self.assertEqual(session.state.speed, 1.5)
            self.assertEqual(session.state.rotation, 90)
            self.assertIn("192.168.1.23:8767", session.state.stream_url)

    def test_direct_cast_remains_active_after_successful_catt_exit(self):
        session = streamer.Session()
        session.state = streamer.SessionState(
            file="movie.mp4", mode="direct", offset=0.0, duration=120,
            device="TV", title="Film",
        )
        caster = mock.Mock()
        caster.poll.return_value = 0  # catt exits on success, Chromecast keeps playing.
        session.caster = caster
        self.assertTrue(session.active())
        session.state = None
        self.assertFalse(session.active())

    def test_direct_start_records_original_audio_for_transcode_resume(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = Path(work)
            media = streamer.MediaInfo(path=root / "movie.mp4", duration=90.0)
            session = streamer.Session()
            proc = mock.MagicMock()
            proc.poll.return_value = 0  # catt successfully sent the cast.
            proc.returncode = 0
            with mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep"), \
                 mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=proc):
                session.start_direct(
                    media, device="TV", title="Film", subs_file=None,
                    subs_disabled=True,
                )
            self.assertEqual(session.state.audio, "original")

    def test_direct_resume_seeks_tv_and_records_real_offset(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            media = streamer.MediaInfo(path=Path(work) / "movie.mp4", duration=90.0)
            session = streamer.Session()
            caster = mock.MagicMock()
            caster.poll.return_value = 0
            caster.returncode = 0
            with mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep"), \
                 mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=caster), \
                 mock.patch.object(streamer.castctl, "seek", return_value=(True, "")) as seek:
                session.start_direct(
                    media, device="TV", title="Film", subs_file=None,
                    subs_disabled=True, offset=51.25,
                )
            seek.assert_called_once_with("TV", 51.25)
            self.assertEqual(session.state.offset, 51.25)

    def test_failed_direct_resume_can_fall_back_to_transcoder(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            media = streamer.MediaInfo(path=Path(work) / "movie.mp4", duration=90.0)
            session = streamer.Session()
            caster = mock.MagicMock()
            caster.poll.return_value = 0
            caster.returncode = 0
            with mock.patch.object(streamer.time, "sleep"), \
            mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=caster), \
                 mock.patch.object(streamer.castctl, "seek", return_value=(False, "Not seekable")):
                with self.assertRaisesRegex(streamer.StreamError, "Direct resume seek failed"):
                    session.start_direct(
                        media, device="TV", title="Film", subs_file=None,
                        subs_disabled=True, offset=51.25,
                    )
            self.assertIsNone(session.state)  # caller may recover using HLS.

    def test_cast_route_preferred_over_other_interfaces(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        fake.getsockname.return_value = ("192.168.1.23", 54000)
        with mock.patch.object(streamer.socket, "socket", return_value=fake):
            self.assertEqual(streamer.host_ip("192.168.1.42"), "192.168.1.23")
        fake.connect.assert_called_once_with(("192.168.1.42", 8009))

    def test_host_ip_skips_unusable_addresses(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        fake.getsockname.return_value = ("127.0.0.1", 54000)
        with mock.patch.object(streamer.socket, "socket", return_value=fake), \
             mock.patch.object(streamer.lan_interfaces, "select_private_lan_ip",
                               return_value="192.168.5.3"):
            self.assertEqual(streamer.host_ip(), "192.168.5.3")

    def test_no_lan_ip_gives_a_clear_error(self):
        with mock.patch.object(streamer.socket, "socket", side_effect=OSError("no route")), \
             mock.patch.object(streamer.lan_interfaces, "select_private_lan_ip",
                               return_value=None):
            with self.assertRaisesRegex(streamer.StreamError, "LAN IPv4") as caught:
                streamer.host_ip("192.168.1.42")
        self.assertEqual(failure_boundary.describe(caught.exception).code,
                         "network.interface_unavailable")
        self.assertEqual(failure_boundary.describe(caught.exception).message,
                         errors.CATALOGUE["network.interface_unavailable"].message)

    def _server_env(self):
        from contextlib import ExitStack
        from tempfile import TemporaryDirectory
        stack = ExitStack()
        root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(mock.patch.object(streamer, "ROOT", root))
        # The real worker selection pins a snapshot under ROOT for the whole process
        # lifetime, which keeps the temp ROOT undeletable on Windows.
        stack.enter_context(mock.patch.object(streamer, "_hls_server_script",
                                              return_value=str(root / "selected-server.py")))
        self.addCleanup(stack.close)
        return root

    def test_an_unrelated_port_owner_is_not_reused(self):
        self._server_env()
        session = streamer.Session()
        with mock.patch.object(streamer, "_port_open", return_value=True), \
             mock.patch.object(streamer, "_server_probe", return_value=(False, None, None)), \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(streamer.StreamError, "occupied"):
                session._start_server()
            popen.assert_not_called()

    def test_existing_healthy_server_is_reused(self):
        self._server_env()
        session = streamer.Session()
        # time.sleep is process-global: count only this thread's waits, so a
        # background thread left by an earlier test cannot fail the reuse path.
        caller, waits, real_sleep = threading.get_ident(), [], streamer.time.sleep

        def sleep(seconds):
            if threading.get_ident() == caller:
                waits.append(seconds)
            else:
                real_sleep(seconds)

        with mock.patch.object(streamer, "_port_open", return_value=True), \
             mock.patch.object(streamer, "_server_probe",
                               return_value=(True, "192.168.1.23", 4321)), \
             mock.patch.object(streamer.time, "sleep", sleep), \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            session._start_server("192.168.1.23", "192.168.1.50")
            popen.assert_not_called()
            self.assertEqual(waits, [])
            self.assertIsNone(session.server)

    def test_stalled_health_probe_spends_only_its_share_then_checks_next_port(self):
        self._server_env()
        session = streamer.Session()
        now = [100.0]
        socket_timeouts = []

        class Response:
            status = 200

            @staticmethod
            def read(_limit):
                return streamer.hls_server.HEALTH_BODY

            @staticmethod
            def getheader(name, default=None):
                return {"X-SmoothCast-Pid": "4321",
                        "X-SmoothCast-Bind": "192.168.1.23",
                        "X-SmoothCast-Root": streamer.hls_server.root_fingerprint(
                            streamer.ROOT)}.get(name, default)

        class Connection:
            def __init__(self, _host, port, *, timeout):
                self.port = port
                self.sock = self
                socket_timeouts.append(timeout)

            def connect(self):
                return None

            def settimeout(self, timeout):
                socket_timeouts.append(timeout)

            def request(self, *_args):
                return None

            def getresponse(self):
                if self.port == 12000:
                    # The first candidate accepts the connection but never
                    # returns response headers before its 400ms probe budget.
                    now[0] += streamer.SERVER_PROBE_SECONDS
                    raise streamer.socket.timeout("stalled health response")
                return Response()

            def close(self):
                return None

        with mock.patch.object(streamer, "candidate_ports", return_value=[12000, 12001]), \
             mock.patch.object(streamer, "_port_open", return_value=True), \
             mock.patch.object(streamer, "HTTPConnection", Connection), \
             mock.patch.object(streamer.time, "monotonic", side_effect=lambda: now[0]), \
             mock.patch.object(streamer, "_server_probe", wraps=streamer._server_probe) as probe, \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            session._start_server("192.168.1.23", "192.168.1.50")

        self.assertEqual(session.port, 12001)
        self.assertEqual(probe.call_count, 2)
        self.assertEqual([call.kwargs["deadline"] for call in probe.call_args_list], [102.0, 102.0])
        self.assertTrue(socket_timeouts)
        self.assertLessEqual(max(socket_timeouts), streamer.SERVER_PROBE_SECONDS + 1e-9)
        self.assertAlmostEqual(now[0], 100.0 + streamer.SERVER_PROBE_SECONDS)
        popen.assert_not_called()

    def test_server_is_bound_to_chosen_interface_and_policy_published(self):
        import server
        root = self._server_env()
        session = streamer.Session()
        with mock.patch.object(streamer, "_port_open", return_value=False), \
             mock.patch.object(streamer, "_server_healthy", return_value=True), \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = None
            session._start_server("192.168.1.23", "192.168.1.50")
        self.assertEqual(len(popen.call_args.args), 1, "Popen accepts one argv list")
        command = popen.call_args.args[0]
        self.assertEqual(command[-2:], ["--bind", "192.168.1.23"])
        self.assertNotIn("0.0.0.0", command)
        policy = server.load_policy(root)
        self.assertEqual(policy.hosts, frozenset({"192.168.1.23", "192.168.1.50"}))
        self.assertFalse(policy.any_private)
        self.assertTrue(server.client_allowed("192.168.1.23", policy))
        self.assertTrue(server.client_allowed("192.168.1.50", policy))
        self.assertTrue(server.client_allowed("127.0.0.1", policy))
        self.assertFalse(server.client_allowed("192.168.1.99", policy))
        self.assertFalse(server.client_allowed("8.8.8.8", policy))

    def test_unknown_receiver_keeps_private_lan_fallback_on_reuse(self):
        import server
        root = self._server_env()
        session = streamer.Session()
        token = "a" * 32
        with mock.patch.object(streamer, "_port_open", return_value=True), mock.patch.object(
            streamer, "_server_probe", return_value=(True, "192.168.1.23", 4321)
        ):
            session._start_server("192.168.1.23", None, token=token)
        policy = server.load_policy(root)
        self.assertTrue(policy.any_private)
        self.assertTrue(server.client_allowed("192.168.1.50", policy))
        self.assertFalse(server.client_allowed("8.8.8.8", policy))
        self.assertEqual(policy.token, token)
        self.assertTrue(server.public_resource(f"/movie-{token}.m3u8", policy.token))
        self.assertFalse(server.public_resource("/movie-" + "b" * 32 + ".m3u8", policy.token))

    def test_server_command_carries_port_bind_and_frozen_launcher(self):
        """Source and PyInstaller launches both pass --port and --bind through."""
        import frozen_runtime
        for frozen in (False, True):
            with self.subTest(frozen=frozen):
                self._server_env()
                session = streamer.Session()
                with mock.patch.object(frozen_runtime, "is_frozen", return_value=frozen), \
                     mock.patch.object(streamer, "_port_open", return_value=False), \
                     mock.patch.object(streamer, "_server_healthy", return_value=True), \
                     mock.patch.object(streamer.subprocess, "Popen") as popen:
                    popen.return_value.poll.return_value = None
                    session._start_server("192.168.1.23", "192.168.1.50")
                worker = (frozen_runtime.SERVER_FLAG if frozen
                          else streamer._hls_server_script())
                self.assertEqual(
                    popen.call_args.args[0],
                    [sys.executable, worker, "--port", str(session.port),
                     "--bind", "192.168.1.23"])

    def test_reused_server_on_another_interface_is_replaced_only_if_ours(self):
        self._server_env()
        session = streamer.Session()
        stale = (True, "192.168.1.99", 4321)
        with mock.patch.object(streamer, "_port_open", side_effect=[True, False]), \
             mock.patch.object(streamer, "_server_probe", return_value=stale), \
             mock.patch.object(streamer, "_server_healthy", return_value=True), \
             mock.patch.object(streamer, "_pid_is_ours", return_value=True), \
             mock.patch.object(streamer, "_terminate_pid") as terminate, \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = None
            session._start_server("192.168.1.23", "192.168.1.50")
        terminate.assert_called_once_with(4321, "server")
        popen.assert_called_once()

    def test_unverifiable_unbound_server_is_not_killed_or_reused(self):
        self._server_env()
        session = streamer.Session()
        legacy = (True, None, 4321)  # Predates the access restriction.
        with mock.patch.object(streamer, "_port_open", return_value=True), \
             mock.patch.object(streamer, "_server_probe", return_value=legacy), \
             mock.patch.object(streamer, "_pid_is_ours", return_value=False), \
             mock.patch.object(streamer, "_terminate_pid") as terminate, \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            # Every candidate is held, so the unverifiable server is left alone
            # and no fallback port exists (#215): fail clearly, start nothing.
            with self.assertRaisesRegex(streamer.StreamError, "occupied"):
                session._start_server("192.168.1.23", "192.168.1.50")
        terminate.assert_not_called()
        popen.assert_not_called()

    def test_failed_server_process_is_detected_immediately(self):
        self._server_env()
        session = streamer.Session()
        # The real worker selection pins a snapshot under ROOT for the whole process
        # lifetime, which keeps the temp ROOT undeletable on Windows.
        with mock.patch.object(streamer, "_port_open", return_value=False), \
             mock.patch.object(streamer, "_hls_server_script", return_value=str(streamer.SERVER_SCRIPT)), \
             mock.patch.object(streamer, "_server_healthy", return_value=False), \
             mock.patch.object(streamer.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = 1
            with self.assertRaisesRegex(streamer.StreamError, "exited"):
                session._start_server()

    def test_reused_pid_is_never_killed(self):
        with mock.patch.object(streamer.process_identity, "psutil", None), \
             mock.patch.object(streamer, "pid_alive", return_value=True), \
             mock.patch.object(Path, "read_bytes", return_value=b"/usr/bin/firefox\0--new-window\0"), \
             mock.patch.object(streamer.os, "kill") as kill:
            for role in ("server", "encoder", "caster"):
                self.assertFalse(streamer._pid_is_ours(12345, role))
                streamer._terminate_pid(12345, role)
            kill.assert_not_called()

    def test_only_expected_process_command_lines_can_be_restored(self):
        cases = (
            ("server", f"/usr/bin/python3\0{streamer.SERVER_SCRIPT}\0".encode()),
            ("encoder", f"ffmpeg\0-progress\0{streamer.PROGRESS_FILE}\0".encode()),
            ("caster", b"/usr/bin/python3\0/usr/local/bin/catt\0-d\0TV\0cast\0"),
        )
        with mock.patch.object(streamer.process_identity, "psutil", None), \
             mock.patch.object(streamer.platform, "system", return_value="Linux"), \
             mock.patch.object(streamer, "pid_alive", return_value=True):
            for role, command in cases:
                with self.subTest(role=role), mock.patch.object(Path, "read_bytes", return_value=command):
                    self.assertTrue(streamer._pid_is_ours(12345, role))
                    self.assertFalse(streamer._pid_is_ours(12345, "unknown"))

    def test_stale_session_pids_are_not_adopted(self):
        state = streamer.SessionState(
            file="/tmp/missing.mp4", mode="transcode", offset=0, duration=90,
            device="TV", title="Missing", ffmpeg_pid=123, server_pid=124, caster_pid=125,
        )
        session = streamer.Session()
        with mock.patch.object(streamer, "_pid_is_ours", return_value=False):
            session.restore(state)
            self.assertFalse(session.active())
            self.assertIsNone(session.ffmpeg)
            self.assertIsNone(session.server)
            self.assertIsNone(session.caster)


if __name__ == "__main__":
    unittest.main()


class OneSegmentHlsTests(unittest.TestCase):
    """A very short clip can finalise with one complete HLS segment."""

    def _session(self, root, returncode):
        session = streamer.Session()
        proc = mock.MagicMock()
        proc.poll.return_value = returncode
        proc.returncode = returncode
        session.ffmpeg = proc
        return session

    def test_segment_wait_surfaces_unexpected_progress_reader_errors(self):
        session = self._session(Path("."), None)
        with mock.patch.object(
                session, "_read_progress",
                side_effect=RuntimeError("broken progress reader")):
            with self.assertRaisesRegex(RuntimeError, "broken progress reader"):
                session._wait_for_segments(1.0)

    def test_finalised_single_segment_playlist_is_accepted(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "segment-00000.ts").write_bytes(b"TS")
            (root / "movie.m3u8").write_text(
                "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n"
                "segment-00000.ts\n#EXT-X-ENDLIST\n",
                encoding="utf-8",
            )
            session = self._session(root, 0)
            with mock.patch.object(streamer, "ROOT", root):
                self.assertTrue(session._wait_for_segments(1.0))

    def test_single_segment_playlist_with_missing_segment_is_rejected(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "movie.m3u8").write_text(
                "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n"
                "segment-00000.ts\n#EXT-X-ENDLIST\n",
                encoding="utf-8",
            )
            session = self._session(root, 0)
            with mock.patch.object(streamer, "ROOT", root):
                self.assertFalse(session._wait_for_segments(0.5))

    def test_failed_encode_does_not_accept_a_single_segment(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "segment-00000.ts").write_bytes(b"TS")
            (root / "movie.m3u8").write_text(
                "#EXTM3U\n#EXTINF:2.0,\nsegment-00000.ts\n#EXT-X-ENDLIST\n",
                encoding="utf-8",
            )
            session = self._session(root, 1)
            with mock.patch.object(streamer, "ROOT", root):
                self.assertFalse(session._wait_for_segments(0.5))

    def test_unfinalised_playlist_after_exit_is_rejected(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "segment-00000.ts").write_bytes(b"TS")
            (root / "movie.m3u8").write_text(
                "#EXTM3U\n#EXTINF:2.0,\nsegment-00000.ts\n",
                encoding="utf-8",
            )
            session = self._session(root, 0)
            with mock.patch.object(streamer, "ROOT", root):
                self.assertFalse(session._wait_for_segments(0.5))


class ProgressSamplerTests(unittest.TestCase):
    """SC-069 #78: GTK callbacks read a snapshot sampled off the GTK thread."""

    def test_sampler_ignores_historical_segments_and_reads_current_playlist_only(self):
        current, stale = "a" * 32, "b" * 32
        playlist = f"movie-{current}.m3u8"
        pattern = f"segment-{current}-*.ts"
        with TemporaryDirectory() as work:
            root = Path(work)
            for index in range(10_000):
                (root / f"segment-{stale}-{index:05d}.ts").touch()
            (root / f"segment-{current}-00000.ts").touch()
            (root / playlist).write_text(
                "#EXTM3U\n#EXTINF:2.0,\n"
                f"segment-{current}-00000.ts\nsegment-{stale}-00000.ts\n",
                encoding="utf-8",
            )

            session = streamer.Session()
            session._playlist_name = playlist
            session._segment_pattern = pattern
            original_count = session._count_segments
            sampled = 0
            enough_samples = threading.Event()

            def count(*args):
                nonlocal sampled
                result = original_count(*args)
                sampled += 1
                if sampled >= 4:  # prime read plus three regular sampler ticks
                    enough_samples.set()
                return result

            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch("os.scandir", wraps=os.scandir) as scan, \
                 mock.patch.object(session, "_count_segments", side_effect=count):
                session._start_sampler()
                try:
                    self.assertTrue(enough_samples.wait(3))
                    self.assertEqual(session.segment_count(), 1)
                    self.assertGreaterEqual(sampled, 4)
                    self.assertEqual(scan.call_count, 0)

                    (root / f"segment-{current}-00001.ts").touch()
                    (root / playlist).write_text(
                        "#EXTM3U\n#EXTINF:2.0,\n"
                        f"segment-{current}-00000.ts\n"
                        f"segment-{current}-00001.ts\n"
                        f"segment-{stale}-00001.ts\n",
                        encoding="utf-8",
                    )
                    self.assertEqual(original_count(root, pattern, playlist), 2)
                finally:
                    session._stop_sampler()

    def test_progress_and_segment_count_are_cache_only(self):
        session = streamer.Session()
        session._progress_snapshot = progress_model.Progress(speed=1.5, out_time=4.0)
        session._segments_snapshot = 7
        with mock.patch.object(
                streamer.Session, "_read_progress",
                side_effect=AssertionError("must not read disk")), \
             mock.patch.object(streamer, "ROOT") as root:
            self.assertEqual(session.progress().speed, 1.5)
            self.assertEqual(session.segment_count(), 7)
            root.glob.assert_not_called()

    def test_retired_sampler_cannot_publish_after_a_replacement_starts(self):
        session = streamer.Session()
        old_blocked = threading.Event()
        new_blocked = threading.Event()
        release_old = threading.Event()
        release_new = threading.Event()
        old_threads = []
        old_reads = []
        old_progress = progress_model.Progress(speed=1.0)
        new_progress = progress_model.Progress(speed=2.0)

        def read_progress(_path):
            worker = threading.current_thread()
            if worker is threading.main_thread():
                return new_progress if old_blocked.is_set() else old_progress
            if not old_threads:
                old_threads.append(worker)
            if worker is old_threads[0]:
                old_reads.append(worker)
                old_blocked.set()
                release_old.wait(5)
                return old_progress
            new_blocked.set()
            release_new.wait(5)
            return new_progress

        with (
            mock.patch.object(session, "_read_progress", side_effect=read_progress),
            mock.patch.object(session, "_count_segments", return_value=3),
        ):
            session._start_sampler()
            old_worker = session._sampler
            try:
                self.assertTrue(old_blocked.wait(2))
                session._start_sampler()  # its one-second join cannot unblock the old read
                self.assertTrue(new_blocked.wait(2))
                self.assertIsNot(session._sampler, old_worker)
                self.assertTrue(old_worker.is_alive())
                release_old.set()
                old_worker.join(0.75)
                self.assertFalse(old_worker.is_alive())
                self.assertEqual(session.progress(), new_progress)
                self.assertEqual(len(old_reads), 1)
            finally:
                release_old.set()
                release_new.set()
                session._stop_sampler()
                old_worker.join(2)

    def test_stopped_sampler_never_publishes_to_the_next_session(self):
        # #800: pause sampler A inside its read, stop A (bounded), start B,
        # then release A — A must not surface its stale metrics over B's.
        session = streamer.Session()
        old_blocked = threading.Event()
        release_old = threading.Event()
        new_published = threading.Event()
        old_threads = []
        a_progress = progress_model.Progress(speed=1.0)
        b_progress = progress_model.Progress(speed=3.0)

        def read_progress(_path):
            worker = threading.current_thread()
            if worker is threading.main_thread():
                return b_progress
            if not old_threads:
                old_threads.append(worker)
            if worker is old_threads[0]:
                old_blocked.set()
                release_old.wait(5)  # A hangs inside its disk read
                return a_progress
            new_published.set()
            return b_progress

        with (
            mock.patch.object(session, "_read_progress", side_effect=read_progress),
            mock.patch.object(session, "_count_segments", return_value=2),
        ):
            session._start_sampler()
            a_worker = session._sampler
            try:
                self.assertTrue(old_blocked.wait(2))
                session._stop_sampler()
                # Bounded stop: it returned although A is still stuck in its read.
                self.assertFalse(release_old.is_set())
                self.assertTrue(a_worker.is_alive())
                session._start_sampler()
                self.assertTrue(new_published.wait(2))  # normal B progress reported
                release_old.set()
                a_worker.join(1.0)
                self.assertFalse(a_worker.is_alive())
                self.assertEqual(session.progress(), b_progress)  # B never holds A data
                self.assertEqual(session.segment_count(), 2)
            finally:
                release_old.set()
                session._stop_sampler()
                a_worker.join(2)

    def test_restore_direct_does_not_start_an_hls_sampler_or_read_its_files(self):
        session = streamer.Session()
        state = streamer.SessionState(file="film.mp4", mode="direct", offset=0,
                                      duration=60, device="TV", title="Film")
        with (
            mock.patch.object(session, "_read_progress") as progress,
            mock.patch.object(session, "_count_segments") as segments,
            mock.patch.object(session, "_start_sampler", wraps=session._start_sampler) as start,
        ):
            try:
                session.restore(state)
                progress.assert_not_called()
                segments.assert_not_called()
                start.assert_not_called()
                self.assertIsNone(session._sampler)
                self.assertTrue(session.active())
            finally:
                session._stop_sampler()

    def test_restore_transcode_samples_then_direct_retires_the_sampler_and_snapshot(self):
        session = streamer.Session()
        state = streamer.SessionState(
            file="film.mp4", mode="transcode", offset=0, duration=60, device="TV", title="Film",
            stream_url="http://192.168.1.14:8767/movie.m3u8",
        )
        sample = progress_model.Progress(speed=1.5, out_time=8.0)
        with (
            mock.patch.object(session, "_read_progress", return_value=sample),
            mock.patch.object(session, "_count_segments", return_value=4),
        ):
            try:
                session.restore(state)
                worker = session._sampler
                self.assertTrue(worker.is_alive())
                self.assertEqual(session.progress(), sample)
                self.assertEqual(session.segment_count(), 4)
                session.restore(replace(state, mode="direct", stream_url=""))
                self.assertFalse(worker.is_alive())
                self.assertIsNone(session._sampler)
                self.assertEqual(session.progress(), progress_model.EMPTY)
                self.assertEqual(session.segment_count(), 0)
            finally:
                session._stop_sampler()

    def test_sampler_primes_the_snapshot_and_stops_cleanly(self):
        session = streamer.Session()
        with mock.patch.object(session, "_read_progress",
                               return_value=progress_model.Progress(speed=2.0)), \
             mock.patch.object(session, "_count_segments", return_value=3):
            session._start_sampler()
            scope = session._sampler_scope
            self.assertIsNotNone(scope)
            self.assertEqual(session.progress(), progress_model.Progress(speed=2.0))
            self.assertEqual(session.segment_count(), 3)
            session._stop_sampler()
        self.assertTrue(scope.cancelled)
        self.assertIsNone(session._sampler)

def test_receiver_confirmation_allows_slow_connection_and_bounds_each_poll():
    session = streamer.Session()
    clock = [0.0]
    calls = []

    def info(_device, *, timeout):
        calls.append(timeout)
        clock[0] += min(7.0, timeout)
        return {"player_state": "PLAYING", "content_id": "ours"} if clock[0] >= 21 else None

    with mock.patch.object(streamer.time, "monotonic", side_effect=lambda: clock[0]), \
         mock.patch.object(streamer.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)), \
         mock.patch.object(streamer.castctl, "info", side_effect=info):
        session._await_receiver("Living Room TV", lambda state: bool(state and state.get("content_id") == "ours"))
    assert clock[0] >= 21
    assert all(0 < timeout <= 8 for timeout in calls)


def test_receiver_confirmation_explains_missing_and_incomplete_status():
    import pytest

    for reply, code, message in (
        (None, "cast.receiver_offline", "did not return status"),
        ({"volume_level": 0.5}, "cast.status_unavailable", "did not report playback state"),
        ({"player_state": "IDLE"}, "cast.playback_unconfirmed", "did not confirm playback"),
    ):
        session = streamer.Session()
        clock = [0.0]
        calls = []

        def info(_device, *, timeout):
            calls.append(timeout)
            clock[0] += timeout
            return reply

        with mock.patch.object(streamer.time, "monotonic", side_effect=lambda: clock[0]), \
             mock.patch.object(streamer.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)), \
             mock.patch.object(streamer.castctl, "info", side_effect=info):
            with pytest.raises(streamer.StreamPreparationError, match=message) as error:
                session._await_receiver("Living Room TV", lambda _: False, timeout=9)
        assert error.value.code == code
        assert clock[0] == 9
        assert calls == [8.0, 0.75]


def _idle_await(statuses, *, exit_code=None, timeout=40.0, output=None, **kwargs):
    """Drive the confirmation wait on a fake clock: (error, status polls, elapsed).

    *output* maps a poll number to a helper line or raw output bytes.
    """
    session = streamer.Session()
    session.caster = SimpleNamespace(poll=lambda: exit_code, stdout=None)
    clock = [0.0]
    calls = []
    def emit(value):
        helper = session._helper_output
        if isinstance(value, bytes):
            helper._consume_chunk(value)
        else:
            helper.feed(value)

    if output is not None:
        session._helper_output = streamer._HelperOutput(session.caster)
        if 0 in output:
            emit(output[0])

    def info(_device, *, timeout):
        calls.append(timeout)
        if output and len(calls) in output:
            emit(output[len(calls)])
        return statuses[min(len(calls), len(statuses)) - 1]

    with mock.patch.object(streamer.castctl, "supports_push_status", return_value=False), \
         mock.patch.object(streamer.castctl, "info", side_effect=info), \
         mock.patch.object(streamer.time, "monotonic", side_effect=lambda: clock[0]), \
         mock.patch.object(streamer.time, "sleep",
                           side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
        try:
            session._await_receiver(
                "Living Room TV", lambda _status: False, timeout=timeout,
                reject_repeated_idle=True, **kwargs)
        except streamer.StreamPreparationError as exc:
            return exc, len(calls), clock[0]
    raise AssertionError("the wait cannot succeed: nothing matches")


def test_direct_load_repeated_idle_is_rejected_before_confirmation_timeout():
    error, polls, elapsed = _idle_await(
        [{"player_state": "BUFFERING"}, {"player_state": "IDLE"}])

    assert isinstance(error, streamer.DirectPlaybackRejected)
    assert polls == 4
    assert elapsed == 0.75


def test_direct_load_idle_before_the_load_lands_is_not_a_rejection():
    error, polls, elapsed = _idle_await([{"player_state": "IDLE"}], timeout=5.0)

    assert not isinstance(error, streamer.DirectPlaybackRejected)
    assert error.code == "cast.playback_unconfirmed"
    assert polls == 20
    assert elapsed == 5.0


def test_direct_load_idle_after_the_helper_exits_cleanly_is_rejected():
    error, polls, elapsed = _idle_await([{"player_state": "IDLE"}], exit_code=0)

    assert isinstance(error, streamer.DirectPlaybackRejected)
    assert polls == 3
    assert elapsed == 0.5


_LOAD_LINE = 'Playing "Film" on "Living Room TV"...\n'
_IDLE = [{"player_state": "IDLE"}]


def test_never_buffered_refusal_is_rejected_soon_after_the_load():
    error, _polls, elapsed = _idle_await(_IDLE, output={0: _LOAD_LINE})

    assert isinstance(error, streamer.DirectPlaybackRejected)
    assert elapsed == streamer.DIRECT_IDLE_QUIET_SECONDS == 10.0


def test_idle_without_a_sent_load_keeps_the_full_wait():
    error, _polls, elapsed = _idle_await(
        _IDLE, timeout=30.0, output={0: 'Casting local file film.mp4...\n'})

    assert not isinstance(error, streamer.DirectPlaybackRejected)
    assert elapsed == 30.0


def test_pre_load_idle_then_buffering_is_not_rejected():
    # IDLE for 15 s while catt connects, LOAD at poll 61, BUFFERING 5 s later.
    error, _polls, elapsed = _idle_await(
        _IDLE * 80 + [{"player_state": "BUFFERING"}], timeout=30.0, output={61: _LOAD_LINE})

    assert not isinstance(error, streamer.DirectPlaybackRejected)
    assert error.code == "cast.playback_unconfirmed"
    assert elapsed == 30.0


@pytest.mark.parametrize("interruption", [
    {"player_state": "BUFFERING", "title": "Other film"}, {"player_state": "UNKNOWN"}, None,
])
def test_a_non_idle_or_missing_status_restarts_the_idle_window(interruption):
    error, _polls, elapsed = _idle_await(
        _IDLE * 20 + [interruption] + _IDLE, output={0: _LOAD_LINE},
        own_load=lambda info: streamer.playback_state.direct_session_matches(info, "Film"))

    assert isinstance(error, streamer.DirectPlaybackRejected)
    assert elapsed == 15.25


def test_helper_output_after_the_load_restarts_the_idle_window():
    error, _polls, elapsed = _idle_await(
        _IDLE, output={0: _LOAD_LINE, 33: '10.0.0.2 - - "GET /?loaded_from_catt" 206 -\n'})

    assert isinstance(error, streamer.DirectPlaybackRejected)
    assert elapsed == 18.0


def test_an_earlier_helpers_load_does_not_arm_a_new_cast():
    session = streamer.Session()
    stale = streamer._HelperOutput(SimpleNamespace(stdout=None))
    stale.feed(_LOAD_LINE)
    session._helper_output = stale
    session.caster = SimpleNamespace(poll=lambda: None, stdout=None)
    clock = [0.0]
    with mock.patch.object(streamer.castctl, "supports_push_status", return_value=False), \
         mock.patch.object(streamer.castctl, "info", return_value=_IDLE[0]), \
         mock.patch.object(streamer.time, "monotonic", side_effect=lambda: clock[0]), \
         mock.patch.object(streamer.time, "sleep",
                           side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)), \
         pytest.raises(streamer.StreamPreparationError) as raised:
        session._await_receiver("TV", lambda _: False, timeout=30.0, reject_repeated_idle=True)

    assert stale.load_sent
    assert not isinstance(raised.value, streamer.DirectPlaybackRejected)
    assert clock[0] == 30.0


def test_direct_cast_reads_the_load_line_from_its_helper_and_keeps_its_output(tmp_path):
    read_end, write_end = os.pipe()
    os.write(write_end, (_LOAD_LINE + "Error: playback failed").encode())
    os.close(write_end)
    media = SimpleNamespace(browser_source=None, path=tmp_path / "film.mp4", duration=10.0)
    session = streamer.Session()
    with os.fdopen(read_end) as stdout, \
         mock.patch.object(streamer.castctl, "reset_status_route"), \
         mock.patch.object(streamer.subprocess, "Popen",
                           return_value=SimpleNamespace(pid=0, poll=lambda: 1, stdout=stdout)), \
         mock.patch.object(session, "_await_receiver", side_effect=streamer.DirectPlaybackRejected), \
         pytest.raises(streamer.DirectPlaybackRejected):
        try:
            session.start_direct(media, device="TV", title="Film", subs_file=None, subs_disabled=True)
        finally:
            detail = session._caster_output("fallback")
    assert session._helper_output.load_sent
    assert detail.endswith("Error: playback failed")


def test_helper_output_never_blocks_on_a_live_helper_and_joins_split_lines():
    read_end, write_end = os.pipe()
    try:
        with os.fdopen(read_end) as stdout:
            output = streamer._HelperOutput(SimpleNamespace(stdout=stdout))
            output.poll()  # nothing written yet: must return, not wait
            os.write(write_end, _LOAD_LINE[:6].encode())
            output.poll()
            assert not output.load_sent
            os.write(write_end, (_LOAD_LINE[6:] + "Error: playback failed").encode())
            output.poll()
            assert output.load_sent
            assert output.text() == _LOAD_LINE + "Error: playback failed"
    finally:
        os.close(write_end)


def test_helper_error_text_survives_where_the_pipe_cannot_be_made_non_blocking():
    # Windows before Python 3.12 has no os.set_blocking for pipes.
    session = streamer.Session()
    session.caster = SimpleNamespace(
        poll=lambda: 1, stdout=SimpleNamespace(fileno=lambda: 7, read=lambda: "Error: no route\n"))
    with mock.patch.object(streamer.os, "set_blocking", side_effect=AttributeError):
        session._helper_output = streamer._HelperOutput(session.caster)

    assert session._caster_output("fallback") == "Error: no route"


def test_partial_helper_output_restarts_the_idle_window():
    error, _polls, elapsed = _idle_await(
        _IDLE, output={0: _LOAD_LINE, 33: b"TV still fetching; no newline yet"})

    assert isinstance(error, streamer.DirectPlaybackRejected)
    assert elapsed == 18.0


def test_helper_output_bounds_unterminated_activity_and_recovers_at_newline():
    output = streamer._HelperOutput(SimpleNamespace(stdout=None))
    limit = output.MAX_LINE_BYTES
    for _ in range(64):
        before = output.count
        output._consume_chunk(b"x" * 65536)
        assert len(output._partial) <= limit
        assert output.count > before
    assert len(output.text()) == limit
    assert not output.load_sent

    # Exactly the retained suffix starts with a fake announcement; it is
    # still the middle of an oversized line, not a new LOAD announcement.
    marker = _LOAD_LINE.encode().rstrip(b"\n")
    output._consume_chunk(marker + b"x" * (limit - len(marker)) + b"\n")
    assert not output.load_sent
    assert len(output.text()) <= limit + 1

    output._consume_chunk(_LOAD_LINE[:6].encode())
    assert not output.load_sent
    output._consume_chunk(_LOAD_LINE[6:].encode())
    assert output.load_sent
    assert output.text().endswith(_LOAD_LINE)


def test_helper_output_retains_only_bounded_completed_diagnostics():
    output = streamer._HelperOutput(SimpleNamespace(stdout=None))
    limit = output.MAX_LINE_BYTES
    for _ in range(30):
        output._consume_chunk(b"x" * (limit + 100) + b"\n")
    assert len(output._lines) == 20
    assert len(output.text()) <= 20 * (limit + 1)
    assert not output.load_sent


@pytest.mark.parametrize("foreign", [
    {"player_state": "BUFFERING", "title": "Other film"},
    {"player_state": "PLAYING", "title": "Other film"},
    {"player_state": "PAUSED", "title": "Other film"},
    {"player_state": "IDLE", "title": "Film"},
])
def test_direct_load_is_not_armed_by_status_that_is_not_our_load(foreign):
    error, _polls, elapsed = _idle_await(
        [foreign, {"player_state": "IDLE"}], timeout=5.0,
        own_load=lambda info: streamer.playback_state.direct_session_matches(info, "Film"))

    assert not isinstance(error, streamer.DirectPlaybackRejected)
    assert elapsed == 5.0


def test_cancel_between_receiver_polls_ignores_late_ready_and_allows_retry():
    import pytest

    session = streamer.Session()
    statuses = [
        {"player_state": "BUFFERING"},
        {"player_state": "PLAYING", "content_id": "ours"},
    ]
    calls = []
    clock = [0.0]
    cancel = threading.Event()

    def info(_device, *, timeout):
        calls.append(timeout)
        return statuses.pop(0)

    def wait(delay):
        clock[0] += delay
        cancel.set()

    def matcher(status):
        return bool(status and status.get("content_id") == "ours")

    with mock.patch.object(streamer.castctl, "supports_push_status", return_value=False), \
         mock.patch.object(streamer.castctl, "info", side_effect=info), \
         mock.patch.object(streamer.time, "monotonic", side_effect=lambda: clock[0]), \
         mock.patch.object(streamer.time, "sleep", side_effect=wait):
        with pytest.raises(streamer.StreamError, match="cancelled while waiting"):
            session._await_receiver("TV", matcher, timeout=5.0, cancel=cancel)
        assert len(calls) == 1
        assert clock[0] == 0.25

        session._await_receiver("TV", matcher, timeout=5.0, cancel=threading.Event())

    assert len(calls) == 2
    assert statuses == []



class CancelledPreparationTests(unittest.TestCase):
    def test_pre_cancelled_transcode_never_probes_or_spawns(self):
        cancel = threading.Event()
        cancel.set()
        session = streamer.Session()
        media = streamer.MediaInfo(path=Path("/unused/movie.mp4"), duration=120)
        with mock.patch.object(streamer, "require_compatible_ffmpeg") as probe, \
             mock.patch.object(streamer.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(streamer.StreamError, "cancelled"):
                session.start_transcode(
                    media, 0, device="TV", quality="balanced", audio_profile="original",
                    subs_file=None, burn_subs=False, title="Film", cancel=cancel,
                )
        probe.assert_not_called()
        spawn.assert_not_called()

    def test_direct_cancel_during_status_route_reset_never_loads(self):
        cancel = threading.Event()
        session = streamer.Session()
        media = streamer.MediaInfo(path=Path("/unused/movie.mp4"), duration=120)
        with mock.patch.object(streamer.castctl, "reset_status_route",
                               side_effect=lambda _device: cancel.set()), \
             mock.patch.object(streamer.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(streamer.StreamError, "cancelled"):
                session.start_direct(media, device="TV", title="Film", subs_file=None,
                                     subs_disabled=True, cancel=cancel)
        spawn.assert_not_called()
        self.assertIsNone(session.state)

    def test_segment_wait_is_woken_by_cancellation(self):
        cancel = mock.Mock(spec=threading.Event)
        cancel.is_set.return_value = False
        cancel.wait.return_value = True
        session = streamer.Session()
        session.ffmpeg = None
        with mock.patch.object(session, "_read_progress", return_value=SimpleNamespace(out_time=0, frame=None)), \
             mock.patch.object(session, "_first_segments_ready", return_value=False), \
             mock.patch.object(streamer.time, "sleep") as sleep:
            self.assertFalse(session._wait_for_segments(30, cancel=cancel))
        cancel.wait.assert_called_once_with(0.05)  # fast HLS poll remains interruptible
        sleep.assert_not_called()

    def test_cancelled_segment_wait_does_not_retry_or_dispatch_load(self):
        cancel = threading.Event()
        with TemporaryDirectory() as work:
            root = Path(work)
            media = streamer.MediaInfo(path=root / "movie.mp4", duration=120)
            session = streamer.Session()
            proc = mock.MagicMock(pid=12345)
            def cancelled_wait(_timeout, *, cancel):
                cancel.set()
                return False
            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(streamer, "host_ip", return_value="192.168.1.23"), \
                 mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
                 mock.patch.object(session, "_start_server"), \
                 mock.patch.object(session, "_start_sampler"), \
                 mock.patch.object(session, "_wait_for_segments", side_effect=cancelled_wait) as wait, \
                 mock.patch.object(session, "_begin_attempt", return_value="test"), \
                 mock.patch.object(session, "_end_attempt") as end, \
                 mock.patch.object(streamer, "_terminate") as terminate, \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as spawn:
                with self.assertRaisesRegex(streamer.StreamError, "cancelled"):
                    session.start_transcode(
                        media, 0, device="TV", quality="balanced", audio_profile="original",
                        subs_file=None, burn_subs=False, title="Film", cancel=cancel,
                    )
            wait.assert_called_once()
            spawn.assert_called_once()
            terminate.assert_called_once_with(proc)
            self.assertEqual(end.call_args.args[0], "cancelled")
            self.assertIsNone(session.ffmpeg)
            self.assertIsNone(session.state)

    def test_cancelled_attempt_is_not_an_encoder_failure(self):
        self.assertEqual(streamer._transcode_outcome_event("cancelled"),
                         ("transcode_stop", "stopped"))


class StreamerInputGuardTests(unittest.TestCase):
    def test_atempo_filters_terminates_for_non_finite_speed(self):
        for speed in (float("inf"), float("-inf"), float("nan"), 1e308):
            out: list = []
            worker = threading.Thread(
                target=lambda s=speed: out.append(streamer.atempo_filters(s)), daemon=True)
            worker.start()
            worker.join(2.0)
            self.assertFalse(worker.is_alive(), f"atempo_filters({speed!r}) hung")
            self.assertLess(len(out[0]), 20)

    def _transcode_args(self, offset, speed):
        with TemporaryDirectory() as work:
            root = Path(work)
            media = streamer.MediaInfo(path=root / "movie.mp4", duration=120.0)
            session = streamer.Session()
            session.used_software_fallback = True
            proc = mock.MagicMock()
            proc.pid = 12345
            proc.poll.return_value = None
            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(streamer, "host_ip", return_value="192.168.1.23"), \
                 mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
                 mock.patch.object(session, "_start_server"), \
                 mock.patch.object(session, "_wait_for_segments", return_value=True), \
                 mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
                session.start_transcode(
                    media, offset, device="TV", device_ip="192.168.1.42",
                    quality="balanced", audio_profile="original",
                    subs_file=None, burn_subs=False, title="Film", speed=speed)
            return popen.call_args_list[0].args[0]

    def test_transcode_args_never_carry_non_finite_readrate_or_seek(self):
        args = self._transcode_args(float("inf"), float("inf"))
        self.assertEqual(args[args.index("-readrate") + 1], "100")
        self.assertEqual(args[args.index("-ss") + 1], "119.0")
        args = self._transcode_args(float("nan"), float("nan"))
        self.assertEqual(args[args.index("-readrate") + 1], "1")
        self.assertEqual(args[args.index("-ss") + 1], "0.0")

    def test_finite_offset_clamps_inf_even_without_duration(self):
        self.assertEqual(streamer._finite_offset(float("inf"), 0), 0.0)
        self.assertEqual(streamer._finite_offset(float("nan"), 0), 0.0)
        self.assertEqual(streamer._finite_offset(-5, 0), 0.0)
        self.assertEqual(streamer._finite_offset(42.5, 0), 42.5)
        self.assertEqual(streamer._finite_offset(500, 120), 119.0)
        self.assertEqual(streamer._finite_offset(float("inf"), 120), 119.0)

    def test_pid_alive_rejects_out_of_range_pid(self):
        for pid in (2 ** 100, 2 ** 63):
            self.assertFalse(streamer.pid_alive(pid))
