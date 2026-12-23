"""Startup orphan recovery: preserve casts and never kill unrelated PIDs.

This suite deliberately mocks all kill operations. No subprocesses, GTK or
Chromecast devices are required.
"""
from pathlib import Path
import os
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import startup_cleanup as cleanup
import streamer
import paths


def process(pid, kind):
    argv = {
        "server": ("python3", str(streamer.SERVER_SCRIPT)),
        "encoder": ("ffmpeg", "-progress", str(streamer.PROGRESS_FILE)),
        "monitor": (
            "ffmpeg", "-filter_complex",
            "ametadata=mode=print:file=/tmp/cast-mon-xyz/in.txt",
        ),
        "local": ("ffplay", "-window_title", "SmoothCast — local playback"),
    }
    return cleanup.Process(pid, kind, 100, argv[kind])


class StartupCleanupTests(unittest.TestCase):
    def test_only_project_owned_command_signatures_match(self):
        self.assertIsNone(cleanup.process_kind(("ffmpeg", "-i", "other.mp4")))
        self.assertIsNone(cleanup.process_kind(("catt", "-d", "TV", "cast", "https://x")))
        self.assertIsNone(cleanup.process_kind(("python3", "-c", "print(1)", str(streamer.SERVER_SCRIPT))))
        self.assertIsNone(cleanup.process_kind(("ffplay", "-i", "video.mp4")))
        for kind in ("server", "encoder", "monitor", "local"):
            self.assertEqual(cleanup.process_kind(process(100, kind).argv), kind)

    def test_existing_kept_hls_stream_survives_relaunch(self):
        with TemporaryDirectory() as d:
            processes = [process(100, "server"), process(101, "encoder"),
                         process(102, "monitor")]
            state = streamer.SessionState(
                file="/x", mode="transcode", offset=0, duration=10,
                device="TV", title="Film", server_pid=100, ffmpeg_pid=101,
            )
            with mock.patch.object(cleanup, "discover", return_value=processes), \
                 mock.patch.object(streamer, "load_session", return_value=state), \
                 mock.patch.object(cleanup, "_stop_orphans") as stop:
                report = cleanup.cleanup_before_window(
                    keep_streaming=True, temp_root=Path(d),
                )
            self.assertTrue(report.retained_stream)
            self.assertEqual(report.preserved, [100, 101])
            self.assertEqual([p.pid for p in stop.call_args.args[0]], [102])

    def test_retained_hls_stream_keeps_its_final_segments(self):
        # A kept HLS cast is still draining on the receiver; its final
        # playlist and segments must survive cleanup or the receiver would
        # start 404ing ranges mid-film.
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "segment-00000.ts").write_text("segment")
            (root / "segment-00001.ts").write_text("segment")
            (root / "movie.m3u8").write_text(
                "#EXTM3U\n#EXTINF:2,\nsegment-00001.ts\n#EXT-X-ENDLIST\n")
            processes = [process(100, "server"), process(101, "encoder")]
            state = streamer.SessionState(
                file="/x", mode="transcode", offset=0, duration=10,
                device="TV", title="Film", server_pid=100, ffmpeg_pid=101,
            )
            with mock.patch.object(cleanup, "discover", return_value=processes), \
                 mock.patch.object(streamer, "load_session", return_value=state), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(cleanup, "_stop_orphans"):
                report = cleanup.cleanup_before_window(
                    keep_streaming=True, temp_root=root,
                )
            self.assertTrue(report.retained_stream)
            self.assertEqual(report.files_removed, 0)
            self.assertTrue((root / "segment-00000.ts").exists())
            self.assertTrue((root / "segment-00001.ts").exists())
            self.assertTrue((root / "movie.m3u8").exists())

    def test_reused_server_without_saved_pid_is_preserved(self):
        with TemporaryDirectory() as d:
            processes = [process(100, "server"), process(101, "encoder")]
            state = streamer.SessionState(
                file="/x", mode="transcode", offset=0, duration=10,
                device="TV", title="Film", ffmpeg_pid=101,
            )
            with mock.patch.object(cleanup, "discover", return_value=processes), \
                 mock.patch.object(streamer, "load_session", return_value=state), \
                 mock.patch.object(cleanup, "_stop_orphans") as stop:
                report = cleanup.cleanup_before_window(
                    keep_streaming=True, temp_root=Path(d),
                )
            self.assertEqual(report.preserved, [100, 101])
            self.assertEqual(stop.call_args.args[0], [])

    def test_orphans_and_hls_files_are_cleaned_without_touching_logs(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "segment-00001.ts").write_text("segment")
            generation = "d" * 32
            (root / f"segment-{generation}-00001.m4s").write_text("fragment")
            (root / f"init-{generation}.mp4").write_text("init")
            (root / "init-user.mp4").write_text("preserve")
            (root / "movie.m3u8").write_text("playlist")
            (root / "ffmpeg.log").write_text("keep logs")
            processes = [process(100, "server"), process(102, "monitor")]
            with mock.patch.object(cleanup, "discover", return_value=processes), \
                 mock.patch.object(streamer, "load_session", return_value=None), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(cleanup, "_stop_orphans") as stop:
                report = cleanup.cleanup_before_window(
                    keep_streaming=True, temp_root=root,
                )
            self.assertFalse(report.retained_stream)
            self.assertEqual([p.pid for p in stop.call_args.args[0]], [100, 102])
            self.assertEqual(report.files_removed, 4)
            self.assertTrue((root / "ffmpeg.log").exists())
            self.assertTrue((root / "init-user.mp4").exists())

    def test_crash_leftover_font_directories_are_swept_but_not_look_alikes(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            stale = root / ("fonts-" + "a" * 32)
            stale.mkdir()
            (stale / "font-0.ttf").write_text("font")
            user = root / "fonts-user"
            user.mkdir()
            (user / "keep.ttf").write_text("keep")
            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("keep")
            link = root / ("fonts-" + "b" * 32)
            link.symlink_to(outside, target_is_directory=True)
            with mock.patch.object(cleanup, "discover", return_value=[]), \
                 mock.patch.object(streamer, "load_session", return_value=None), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                 mock.patch.object(cleanup, "_stop_orphans"):
                cleanup.cleanup_before_window(keep_streaming=False, temp_root=root)
            self.assertFalse(stale.exists())
            self.assertTrue((user / "keep.ttf").exists())
            self.assertTrue((outside / "keep.txt").exists())

    def test_abandoned_staged_captions_cleaned_but_saved_direct_captions_kept(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            captions = [root / "receiver_subs.srt", root / "burned_subs.srt"]
            for path in captions:
                path.write_bytes(b"staged")
            (root / "ffmpeg.log").write_text("diagnostics preserved")
            with mock.patch.object(cleanup, "discover", return_value=[]), \
                 mock.patch.object(streamer, "load_session", return_value=None), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"):
                result = cleanup.cleanup_before_window(
                    keep_streaming=False, temp_root=root,
                )
            self.assertEqual(result.files_removed, 2)
            self.assertTrue(all(not path.exists() for path in captions))
            self.assertTrue((root / "ffmpeg.log").exists())

            (root / "receiver_subs.srt").write_bytes(b"still in use")
            saved = streamer.SessionState(
                file="/elsewhere/movie.mp4", mode="direct", offset=0,
                duration=5, device="TV", title="A film",
            )
            with mock.patch.object(cleanup, "discover", return_value=[]), \
                 mock.patch.object(streamer, "load_session", return_value=saved), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"):
                result = cleanup.cleanup_before_window(
                    keep_streaming=True, temp_root=root,
                )
            self.assertTrue(result.retained_stream)
            self.assertEqual((root / "receiver_subs.srt").read_bytes(), b"still in use")

    def test_disabled_keep_streaming_discards_saved_session(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "session.json").write_text("state")
            state = streamer.SessionState(
                file="/x", mode="transcode", offset=0, duration=10,
                device="TV", title="Film", server_pid=100, ffmpeg_pid=101,
            )
            with mock.patch.object(cleanup, "discover", return_value=[
                    process(100, "server"), process(101, "encoder")]), \
                 mock.patch.object(streamer, "load_session", return_value=state), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(cleanup, "_stop_orphans") as stop:
                report = cleanup.cleanup_before_window(
                    keep_streaming=False, temp_root=root,
                )
            self.assertFalse(report.retained_stream)
            self.assertEqual([p.pid for p in stop.call_args.args[0]], [100, 101])
            self.assertFalse((root / "session.json").exists())

    def test_direct_stream_state_is_preserved_for_device_validation(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "session.json").write_text("keep me")
            (root / "movie.m3u8").write_text("old stream")
            (root / "segment-00001.ts").write_text("old segment")
            state = streamer.SessionState(
                file="/x", mode="direct", offset=0, duration=10,
                device="TV", title="Film",
            )
            with mock.patch.object(cleanup, "discover", return_value=[]), \
                 mock.patch.object(streamer, "load_session", return_value=state), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"):
                report = cleanup.cleanup_before_window(
                    keep_streaming=True, temp_root=root,
                )
            self.assertTrue(report.retained_stream)
            self.assertTrue((root / "session.json").exists())
            self.assertFalse((root / "movie.m3u8").exists())
            self.assertFalse((root / "segment-00001.ts").exists())
            self.assertEqual(report.files_removed, 2)

    def test_surviving_encoder_retains_stream_files_until_next_clean_launch(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            playlist = root / streamer.HLS_NAME
            playlist.write_text("still in use")
            with mock.patch.object(cleanup, "discover") as discover, \
                 mock.patch.object(cleanup, "_same_process", return_value=True), \
                 mock.patch.object(cleanup.platform, "system", return_value="Linux"), \
                 mock.patch.object(cleanup.os, "kill"), \
                 mock.patch.object(cleanup.signal, "SIGKILL", 9, create=True), \
                 mock.patch.object(streamer, "load_session", return_value=None), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"):
                discover.return_value = [process(100, "encoder")]
                report = cleanup.cleanup_before_window(keep_streaming=False, temp_root=root, grace=0)
                self.assertEqual(report.unresolved, [100])
                self.assertEqual(report.stopped, [])
                self.assertTrue(report.errors)
                self.assertTrue(playlist.exists())
                discover.return_value = []
                cleanup.cleanup_before_window(keep_streaming=False, temp_root=root, grace=0)
                self.assertFalse(playlist.exists())

    def test_pid_reuse_never_receives_a_signal(self):
        p = process(100, "server")
        newer = cleanup.Process(100, p.kind, p.start_ticks + 1, p.argv)
        with mock.patch.object(cleanup, "inspect_process", return_value=newer), \
             mock.patch.object(cleanup.os, "kill") as kill:
            cleanup._stop_orphans(
                [p], Path("/proc"), cleanup.CleanupReport(), 0,
            )
            kill.assert_not_called()

    @unittest.skipIf(os.name == "nt", "POSIX /proc process identity and signals")
    def test_verified_stale_process_gets_bounded_sigterm_and_sigkill(self):
        proc = process(100, "encoder")
        report = cleanup.CleanupReport()
        with mock.patch.object(cleanup.platform, "system", return_value="Darwin"), \
             mock.patch.object(cleanup, "_same_process", side_effect=[True, True, True, False]), \
             mock.patch.object(cleanup.process_identity, "signal_verified", return_value=True) as signal:
            cleanup._stop_orphans([proc], Path("/proc"), report, 0.0)
        self.assertEqual(report.stopped, [100])
        self.assertEqual(
            [call.kwargs["force"] for call in signal.call_args_list],
            [False, True],
        )
        self.assertEqual(
            [call.kwargs["expected_environment"] for call in signal.call_args_list],
            [{paths.MEDIA_WORKER_ENV: None}, {paths.MEDIA_WORKER_ENV: None}],
        )

    @unittest.skipIf(os.name == "nt", "POSIX user-id process ownership")
    def test_other_users_processes_are_never_inspected_or_signalled(self):
        with TemporaryDirectory() as d:
            pid = 55001
            folder = Path(d) / str(pid)
            folder.mkdir()
            (folder / "cmdline").write_bytes(
                b"ffmpeg\0-progress\0" + str(streamer.PROGRESS_FILE).encode() + b"\0"
            )
            (folder / "stat").write_text("irrelevant")
            with mock.patch.object(cleanup.os, "getuid", return_value=-1):
                self.assertIsNone(cleanup.inspect_process(pid, Path(d)))

    @unittest.skipIf(os.name == "nt", "Linux /proc process start-time parser")
    def test_proc_starttime_with_parentheses_in_command_name(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            pid = 54721
            location = root / str(pid)
            location.mkdir()
            (location / "cmdline").write_bytes(
                b"ffmpeg\0-progress\0" + str(streamer.PROGRESS_FILE).encode()
                + b"\0"
            )
            fields = ["S"] + ["0"] * 18 + ["7319"] + ["0"] * 3
            (location / "stat").write_text(
                f"{pid} (ffmpeg (worker)) " + " ".join(fields)
            )
            (location / "environ").write_bytes(b"A=1\0")
            found = cleanup.inspect_process(pid, root)
            self.assertIsNotNone(found)
            self.assertTrue(found.scope_known)
            self.assertEqual(found.start_ticks, 7319)
            self.assertEqual(found.kind, "encoder")

    @unittest.skipIf(os.name == "nt", "POSIX user-id process ownership")
    def test_only_owned_orphan_meter_directories_are_removed(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            old = root / "cast-mon-old"
            old.mkdir()
            (old / "in.txt").write_text("x")
            fresh = root / "cast-mon-new"
            fresh.mkdir()
            unrelated = root / "unrelated"
            unrelated.mkdir()
            os.utime(old, (1, 1))
            with mock.patch.object(cleanup, "discover", return_value=[]), \
                 mock.patch.object(streamer, "load_session", return_value=None), \
                 mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "SESSION_FILE", root / "session.json"), \
                 mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"):
                report = cleanup.cleanup_before_window(
                    keep_streaming=False, temp_root=root,
                )
            self.assertEqual(report.temp_dirs_removed, 2)
            self.assertFalse(old.exists())
            self.assertFalse(fresh.exists())
            self.assertTrue(unrelated.exists())


if __name__ == "__main__":
    unittest.main()


def test_explicit_cleanup_recognises_only_exact_previous_server_path(tmp_path):
    old = str(tmp_path / "SmoothCast" / "src" / "server.py")
    with mock.patch.object(cleanup, "EXTRA_SERVER_SCRIPTS", (old,)):
        assert cleanup.process_kind(("python3", old)) == "server"
        assert cleanup.process_kind(("python3", str(tmp_path / "unrelated" / "server.py"))) is None
        assert cleanup.process_kind(("python3", "-c", "print(1)", old)) is None


WORKER = "a" * 32


def test_scope_read_from_environ_defaults_to_legacy():
    raw = b"A=1\0" + f"SMOOTHCAST_MEDIA_WORKER={WORKER}".encode() + b"\0"
    assert cleanup._scope_from_environ(raw) == WORKER
    assert cleanup._scope_from_environ(b"A=1\0") is None


def test_default_cleanup_preserves_scoped_worker_helpers_and_scratch(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_MEDIA_WORKER", raising=False)
    scoped = [cleanup.Process(200, "monitor", 1, ("ffmpeg", "-filter_complex",
                                                   f"ametadata=mode=print:file={tmp_path}/cast-mon-w/in.txt"), WORKER),
              cleanup.Process(201, "local", 1, ("ffplay",), WORKER)]
    legacy = process(100, "local")
    (tmp_path / "cast-mon-w").mkdir()
    with mock.patch.object(cleanup, "discover", return_value=[legacy, *scoped]), \
         mock.patch.object(streamer, "load_session", return_value=None), \
         mock.patch.object(streamer, "ROOT", tmp_path / "root"), \
         mock.patch.object(streamer, "PROGRESS_FILE", tmp_path / "root" / "progress.log"), \
         mock.patch.object(cleanup, "_stop_orphans") as stop:
        report = cleanup.cleanup_before_window(keep_streaming=False, temp_root=tmp_path)
    assert [p.pid for p in stop.call_args.args[0]] == [100]
    assert report.preserved == [200, 201]
    assert (tmp_path / "cast-mon-w").exists()


def test_scoped_cleanup_leaves_legacy_helpers_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_MEDIA_WORKER", WORKER)
    mine = cleanup.Process(300, "local", 1, ("ffplay",), WORKER)
    with mock.patch.object(cleanup, "discover", return_value=[process(100, "local"), mine]), \
         mock.patch.object(streamer, "load_session", return_value=None), \
         mock.patch.object(streamer, "ROOT", tmp_path / "root"), \
         mock.patch.object(streamer, "PROGRESS_FILE", tmp_path / "root" / "progress.log"), \
         mock.patch.object(cleanup, "_stop_orphans") as stop:
        cleanup.cleanup_before_window(keep_streaming=False, temp_root=tmp_path)
    assert [p.pid for p in stop.call_args.args[0]] == [300]


def test_malformed_namespace_stops_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_MEDIA_WORKER", "bad")
    with mock.patch.object(cleanup, "_stop_orphans") as stop:
        cleanup.cleanup_before_window(keep_streaming=False, temp_root=tmp_path)
    stop.assert_not_called()



def test_unreadable_proc_namespace_preserves_live_media(tmp_path, monkeypatch):
    import pytest

    if not hasattr(os, "getuid"):
        pytest.skip("POSIX proc identity fixture")
    monkeypatch.setattr(cleanup.platform, "system", lambda: "Linux")
    monkeypatch.delenv("SMOOTHCAST_MEDIA_WORKER", raising=False)
    pid = 54721
    proc = tmp_path / "proc"
    location = proc / str(pid)
    location.mkdir(parents=True)
    (location / "cmdline").write_bytes(b"ffmpeg\0-progress\0" + str(streamer.PROGRESS_FILE).encode() + b"\0")
    (location / "stat").write_text(f"{pid} (ffmpeg) " + " ".join(["S"] + ["0"] * 18 + ["7319"]))
    # No readable environ: do not downgrade it to verified legacy.
    found = cleanup.inspect_process(pid, proc)
    assert found is not None and not found.scope_known
    playlist = tmp_path / streamer.HLS_NAME
    playlist.write_text("still live")
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    with mock.patch.object(cleanup.os, "kill") as kill:
        report = cleanup.cleanup_before_window(keep_streaming=False, proc_root=proc, temp_root=tmp_path)
    kill.assert_not_called()
    assert report.unresolved == [pid] and report.preserved == [pid]
    assert playlist.exists() and report.files_removed == 0
    (location / "environ").write_bytes(b"A=1\0")
    assert cleanup.inspect_process(pid, proc).scope_known


def test_malformed_and_duplicate_namespaces_are_not_legacy():
    import pytest

    for raw in (b"SMOOTHCAST_MEDIA_WORKER=\0",
                b"SMOOTHCAST_MEDIA_WORKER=bad\0",
                (f"SMOOTHCAST_MEDIA_WORKER={WORKER}\0" * 2).encode()):
        with pytest.raises(ValueError):
            cleanup._scope_from_environ(raw)


def test_portable_unreadable_namespace_is_unknown(monkeypatch):
    from types import SimpleNamespace

    identity = SimpleNamespace(pid=400, argv=process(400, "encoder").argv, created_at=1.0)
    monkeypatch.setattr(cleanup.process_identity, "snapshot", lambda _: identity)
    fake = mock.Mock()
    fake.Error = OSError
    fake.Process.return_value.environ.side_effect = PermissionError("denied")
    monkeypatch.setattr(cleanup.process_identity, "psutil", fake)
    found = cleanup.inspect_portable(400)
    assert found is not None and not found.scope_known


def test_namespace_change_before_term_is_unresolved_and_never_signalled(monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(cleanup.platform, "system", lambda: "Linux")
    old = process(100, "encoder")
    for current in (replace(old, scope=WORKER), replace(old, scope_known=False)):
        with mock.patch.object(cleanup, "inspect_process", return_value=current), \
             mock.patch.object(cleanup.os, "kill") as kill:
            report = cleanup.CleanupReport()
            cleanup._stop_orphans([old], Path("/proc"), report, 0)
        kill.assert_not_called()
        assert report.unresolved == [old.pid]
        assert report.scope_unverified
        assert report.stopped == []
