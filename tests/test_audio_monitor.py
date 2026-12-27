"""Audio meter memory and incremental pairing regression tests."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from audio_monitor import AudioMonitor
import audio_monitor
from unittest import mock


class AudioMonitorAudioSelectionTests(unittest.TestCase):
    def test_selected_audio_stream_is_used_for_analysis(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            monitor = AudioMonitor()
            with mock.patch.object(audio_monitor.subprocess, "Popen") as popen:
                popen.return_value.poll.return_value = 0
                monitor.start(Path(folder) / "movie.mkv", [], offset=33,
                              audio_track_index=1)
                args = popen.call_args.args[0]
                filtergraph = args[args.index("-filter_complex") + 1]
                self.assertIn("[0:a:1]aformat=", filtergraph)
                self.assertIn("-ss", args)
                monitor.stop()

    def test_stop_cancels_and_joins_the_owned_sampler(self):
        from task_runtime import Runtime

        # On Windows stop() first tree-kills through taskkill, which needs the real
        # subprocess.Popen that this test replaces; stand in for it on every platform.
        for tree_killed in (True, False):
            with self.subTest(tree_killed=tree_killed):
                monitor = AudioMonitor()
                runtime = Runtime()
                with mock.patch.object(audio_monitor.subprocess, "Popen") as popen, \
                     mock.patch.object(audio_monitor.task_runtime, "shared", return_value=runtime):
                    child = popen.return_value
                    child.poll.return_value = None
                    monitor.start("unused.mkv", [])
                    thread, scope = monitor._thread, monitor._scope
                    self.assertIsNotNone(thread)
                    self.assertIsNotNone(scope)
                    # After start(), which installs the real one on Windows.
                    kill_tree = monitor._kill_tree = mock.Mock(return_value=tree_killed)
                    monitor.stop()
                    self.assertTrue(scope.cancelled)
                    self.assertFalse(thread.is_alive())
                    kill_tree.assert_called_once_with(child.pid)
                    self.assertEqual(child.terminate.call_count, 0 if tree_killed else 1)
                    child.wait.assert_called_once_with(timeout=2)
                self.assertTrue(runtime.shutdown())


class AudioMonitorPairingTests(unittest.TestCase):
    def test_consumes_only_matched_frames_without_retaining_dict_history(self):
        meter = AudioMonitor()
        from audio_monitor import _Reader
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as work:
            meter._rin = _Reader(Path(work) / "in.txt")
            meter._rout = _Reader(Path(work) / "out.txt")
            meter._offset = 100.0
            for start in range(0, 10_000, 200):
                meter._rin.records.extend(
                    {"pts": i * .1, "rms": -24.0} for i in range(start, start + 200)
                )
                meter._rout.records.extend(
                    {"pts": i * .1, "rms": -16.0} for i in range(start, start + 200)
                )
                meter._pair()
                self.assertEqual(meter._rin.records, [])
                self.assertEqual(meter._rout.records, [])
            self.assertEqual(len(meter._times), 10_000)
            sample = meter.sample_at(100.0 + 987.6)
            self.assertIsNotNone(sample)
            self.assertAlmostEqual(sample.in_rms, -24)
            self.assertAlmostEqual(sample.out_rms, -16)

    def test_preserves_unmatched_frames_until_other_branch_catches_up(self):
        meter = AudioMonitor()
        from audio_monitor import _Reader
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as work:
            meter._rin = _Reader(Path(work) / "in.txt")
            meter._rout = _Reader(Path(work) / "out.txt")
            meter._rin.records.extend({"pts": i, "rms": -22} for i in range(3))
            meter._rout.records.append({"pts": 0, "rms": -11})
            meter._pair()
            self.assertEqual(len(meter._times), 1)
            self.assertEqual(len(meter._rin.records), 2)
            self.assertEqual(len(meter._rout.records), 0)
            meter._rout.records.extend({"pts": i, "rms": -11} for i in range(1, 3))
            meter._pair()
            self.assertEqual(len(meter._times), 3)
            self.assertEqual(meter._rin.records, [])
            self.assertEqual(meter._rout.records, [])



class AudioMonitorCoverageTests(unittest.TestCase):
    def test_long_seek_does_not_repeat_last_analysed_window(self):
        monitor = AudioMonitor()
        with monitor._lock:
            monitor._times.extend([0.0, 0.1, 0.2, 0.3])
            for samples in (monitor._in_rms, monitor._out_rms,
                            monitor._in_peak, monitor._out_peak,
                            monitor._in_l, monitor._in_r,
                            monitor._out_l, monitor._out_r):
                samples.extend([-20.0] * 4)
        self.assertIsNotNone(monitor.sample_at(0.32))
        self.assertIsNone(monitor.sample_at(0.4))
        self.assertIsNone(monitor.sample_at(60.0))
        self.assertAlmostEqual(monitor.analyzed_until, 0.3)

    def test_new_decoder_samples_become_available_without_stale_values(self):
        monitor = AudioMonitor()
        with monitor._lock:
            monitor._times.extend([0.0, 0.1])
            for samples in (monitor._in_rms, monitor._out_rms,
                            monitor._in_peak, monitor._out_peak,
                            monitor._in_l, monitor._in_r,
                            monitor._out_l, monitor._out_r):
                samples.extend([-20.0, -15.0])
        self.assertIsNone(monitor.sample_at(20.0))
        with monitor._lock:
            monitor._times.append(20.0)
            for samples in (monitor._in_rms, monitor._out_rms,
                            monitor._in_peak, monitor._out_peak,
                            monitor._in_l, monitor._in_r,
                            monitor._out_l, monitor._out_r):
                samples.append(-10.0)
        self.assertAlmostEqual(monitor.sample_at(20.03).in_rms, -10.0)
        self.assertIsNone(monitor.sample_at(20.51))

    def test_empty_and_before_initial_window_are_unknown(self):
        monitor = AudioMonitor()
        self.assertIsNone(monitor.sample_at(0))
        monitor._offset = 5.0
        with monitor._lock:
            monitor._times.append(5.0)
            for samples in (monitor._in_rms, monitor._out_rms,
                            monitor._in_peak, monitor._out_peak,
                            monitor._in_l, monitor._in_r,
                            monitor._out_l, monitor._out_r):
                samples.append(-30.0)
        self.assertIsNone(monitor.sample_at(4.5))
        self.assertIsNotNone(monitor.sample_at(5.05))
        self.assertIsNone(monitor.sample_at(6.0))


class AudioMonitorReadBoundsTests(unittest.TestCase):
    def test_reader_reads_a_bounded_chunk_per_poll(self):
        from audio_monitor import _Reader

        reader = _Reader(Path("unused"))
        reader._fh = mock.Mock()
        reader._fh.read.return_value = ""
        reader.poll()
        reader._fh.read.assert_called_once_with(audio_monitor._MAX_READ_BYTES)

    def test_unterminated_fragment_is_bounded(self):
        from audio_monitor import _Reader

        reader = _Reader(Path("unused"))

        class Fake:
            sent = False

            def read(self, size):
                if self.sent:
                    return ""
                self.sent = True
                return "x" * (audio_monitor._MAX_PENDING_BYTES + 5000)

        reader._fh = Fake()
        reader.poll()
        self.assertLessEqual(len(reader._pending), audio_monitor._MAX_PENDING_BYTES)

    def test_large_metadata_file_is_consumed_incrementally(self):
        from audio_monitor import _Reader
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as work:
            path = Path(work) / "in.txt"
            lines = []
            for i in range(4000):
                lines.append(f"frame:{i}")
                lines.append("lavfi.astats.Overall.RMS_level=-20.0")
            path.write_text("\n".join(lines) + "\n")

            reader = _Reader(path)
            first = None
            for _ in range(10_000):
                before = len(reader.records)
                reader.poll()
                if first is None and reader.records:
                    first = len(reader.records)
                if len(reader.records) == before:
                    break
            reader.finish()
            # _Reader owns an open file handle; close it before TemporaryDirectory
            # cleanup, which is required on Windows.
            reader._fh.close()
            # The first bounded read cannot consume the whole multi-hour-scale
            # file at once, and repeated polls still recover every record.
            self.assertIsNotNone(first)
            self.assertLess(first, 4000)
            self.assertEqual(len(reader.records), 4000)


    def test_finished_decoder_drains_all_chunks_without_sleeping(self):
        from tempfile import TemporaryDirectory

        for input_count, output_count in ((6000, 6000), (6000, 4500), (0, 0)):
            with self.subTest(input_count=input_count, output_count=output_count):
                with TemporaryDirectory() as work:
                    monitor = AudioMonitor()
                    for side, count, rms in (("in", input_count, -24), ("out", output_count, -16)):
                        path = Path(work) / (side + ".txt")
                        # No final newline: EOF must also finalise the last partial record.
                        payload = "\n".join(
                            f"frame:{i} pts:{i * 4096} pts_time:{i / 10:.1f}\n"
                            f"lavfi.astats.Overall.RMS_level={rms}"
                            for i in range(count)
                        )
                        path.write_text(payload)
                        if count:
                            self.assertGreater(path.stat().st_size, 2 * audio_monitor._MAX_READ_BYTES)
                        setattr(monitor, "_r" + side, audio_monitor._Reader(path))
                    monitor._proc = mock.Mock()
                    monitor._proc.poll.return_value = 0
                    scope = mock.Mock()
                    scope.cancelled = False
                    try:
                        monitor._pump(scope)
                        expected = min(input_count, output_count)
                        self.assertEqual(len(monitor._times), expected)
                        scope.wait.assert_not_called()
                        if expected:
                            sample = monitor.sample_at((expected - 1) / 10 + .01)
                            self.assertIsNotNone(sample)
                            self.assertAlmostEqual(sample.gain_db, 8)
                    finally:
                        monitor.stop()

    def test_finished_decoder_drain_checks_cancellation_between_chunks(self):
        monitor = AudioMonitor()
        monitor._proc = mock.Mock()
        monitor._proc.poll.return_value = 0
        scope = mock.Mock()
        scope.cancelled = False
        monitor._rin = mock.Mock(records=[])
        monitor._rout = mock.Mock(records=[])

        def cancel_after_read():
            scope.cancelled = True
            return True

        monitor._rin.poll.side_effect = cancel_after_read
        monitor._rout.poll.return_value = True
        monitor._pump(scope)
        monitor._rin.poll.assert_called_once()
        monitor._rout.poll.assert_called_once()
        scope.wait.assert_not_called()
        monitor._rin.finish.assert_not_called()
        monitor._rout.finish.assert_not_called()


if __name__ == "__main__":
    unittest.main()


def test_reader_parses_per_channel_peak_levels(tmp_path):
    import audio_monitor
    path = tmp_path / "m.txt"
    path.write_text("frame:0 pts:0 pts_time:0.0\nlavfi.astats.1.Peak_level=-3.5\n"
                    "lavfi.astats.2.Peak_level=-inf\n")
    reader = audio_monitor._Reader(path)
    reader.poll()
    reader.finish()
    assert reader.records[0]["pl"] == -3.5 and reader.records[0]["pr"] == audio_monitor.FLOOR_DB


def test_real_ffmpeg_reports_independent_channel_peaks_through_the_meter(tmp_path):
    """Measured end to end: a generated stereo file with L 20 dB louder than R."""
    import shutil
    import subprocess
    import time
    import pytest
    import live_levels
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    wav = tmp_path / "asym.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=2:sample_rate=44100",
                    "-f", "lavfi", "-i", "sine=f=660:d=2:sample_rate=44100,volume=0.1",
                    "-filter_complex", "[0][1]amerge=inputs=2", str(wav)], check=True, timeout=60)
    monitor = AudioMonitor()
    try:
        monitor.start(wav, ["volume=-6dB"])
        deadline = time.monotonic() + 30
        history = []  # (seconds since start, analyzed_until), kept only when it moves
        began = time.monotonic()
        while monitor.analyzed_until < 1.0 and time.monotonic() < deadline:
            if not history or history[-1][1] != monitor.analyzed_until:
                history.append((round(time.monotonic() - began, 2), monitor.analyzed_until))
            time.sleep(0.05)
        sample = monitor.sample_at(0.5)
        running = monitor.started
    finally:
        monitor.stop()
    detail = (f"analyzed_until history (s, pos)={history[-12:]}, final={monitor.analyzed_until}, "
              f"still running={running}, waited={time.monotonic() - began:.1f}s of 30s, "
              f"ffmpeg={shutil.which('ffmpeg')}, ffmpeg stderr={monitor.stderr_tail!r}")
    assert sample is not None, "no sample at 0.5 s: " + detail
    assert sample.out_peak_l is not None and sample.out_peak_r is not None, "missing channel peak: " + detail
    assert sample.out_peak_l - sample.out_peak_r == pytest.approx(20.0, abs=0.5)
    assert sample.out_peak_l == pytest.approx(sample.in_peak - 6.0, abs=0.5)  # the chain's -6 dB, measured
    meter = live_levels.Meter()
    meter.update(sample, now=0.0)
    payload = meter.payload(now=0.1)
    assert payload["peak_l"] - payload["peak_r"] == pytest.approx(20.0, abs=0.6)


# -- filtergraph path escaping (Windows drive colon and backslashes) ----------------------

def _graph_unescape(text: str) -> str:
    """Undo one level of ffmpeg filtergraph escaping (backslash escapes the next char)."""
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            i += 1
        out.append(text[i])
        i += 1
    return "".join(out)


def test_filter_path_escapes_a_windows_drive_path_for_both_parser_levels():
    value = audio_monitor._filter_path(r"C:\Users\RUNNER~1\AppData\Local\Temp\cast-mon-x\in.txt")
    # Parse as ffmpeg does: the graph parser unescapes once, then the option parser splits
    # on ':' and unescapes again. The path must survive as one value with forward slashes.
    option_text = _graph_unescape(value)
    assert ":" not in option_text.replace("\\:", ""), option_text  # no bare option separator
    assert _graph_unescape(option_text) == "C:/Users/RUNNER~1/AppData/Local/Temp/cast-mon-x/in.txt"


def test_filter_path_leaves_a_posix_temp_path_byte_identical():
    for path in ("/tmp/cast-mon-ab_1/in.txt", "/var/folders/xy/T/cast-mon-9/out.txt"):
        assert audio_monitor._filter_path(path) == path


def test_start_builds_the_filter_with_the_escaped_metadata_paths(tmp_path, monkeypatch):
    seen = {}

    class _Proc:
        def poll(self):
            return 0

    def fake_popen(args, **_kw):
        seen["args"] = args
        return _Proc()

    monkeypatch.setattr(audio_monitor.subprocess, "Popen", fake_popen)
    colon_dir = tmp_path / "C:Temp"
    colon_dir.mkdir()
    monkeypatch.setattr(audio_monitor.tempfile, "mkdtemp", lambda prefix="": str(colon_dir))
    monitor = AudioMonitor()
    try:
        monitor.start(tmp_path / "a.wav", [])
    finally:
        monitor.stop()
    graph = seen["args"][seen["args"].index("-filter_complex") + 1]
    assert "/C\\\\:Temp/in.txt:direct" in graph and "/C\\\\:Temp/out.txt:direct" in graph, graph


def test_real_ffmpeg_writes_metadata_to_a_directory_whose_name_has_a_colon(tmp_path):
    """A colon in the path (a drive letter on Windows) must not split the option; runs on POSIX."""
    import shutil
    import subprocess
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    target = tmp_path / "C:dir" / "in.txt"
    target.parent.mkdir()
    graph = ("[0:a]asetnsamples=1024,astats=metadata=1:reset=1,"
             f"ametadata=mode=print:file={audio_monitor._filter_path(target)}:direct=1[o]")
    run = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=0.2", "-filter_complex", graph,
                          "-map", "[o]", "-f", "null", "-"], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and "lavfi.astats" in target.read_text(), run.stderr


def test_selected_audio_track_is_the_one_measured(tmp_path):
    """Measured: track 0 is loud (0 dB), track 1 is -20 dB; selecting 1 must meter -20 dB."""
    import shutil
    import subprocess
    import time
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    mkv = tmp_path / "two.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=2:sample_rate=44100",
                    "-f", "lavfi", "-i", "sine=f=440:d=2:sample_rate=44100,volume=-20dB",
                    "-map", "0:a", "-map", "1:a", "-c:a", "pcm_s16le", str(mkv)], check=True, timeout=60)
    peaks = {}
    for track in (0, 1):
        monitor = AudioMonitor()
        try:
            monitor.start(mkv, [], audio_track_index=track)
            deadline = time.monotonic() + 30
            while monitor.analyzed_until < 1.0 and time.monotonic() < deadline:
                time.sleep(0.05)
            sample = monitor.sample_at(0.5)
        finally:
            monitor.stop()
        assert sample is not None, f"track {track}: no sample"
        peaks[track] = sample.in_peak
    assert peaks[0] - peaks[1] == pytest.approx(20.0, abs=0.7), peaks


def test_real_ffmpeg_analysis_keeps_no_readings_in_the_temp_dir(tmp_path, monkeypatch):
    """#9836: the temp dir is often RAM (tmpfs); readings must not pile up there."""
    import shutil
    import subprocess
    import time
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    wav = tmp_path / "long.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=300:sample_rate=44100",
                    str(wav)], check=True, timeout=60)
    scratch = tmp_path / "cast-mon-x"
    scratch.mkdir()
    monkeypatch.setattr(audio_monitor.tempfile, "mkdtemp", lambda prefix="": str(scratch))
    monitor = AudioMonitor()
    try:
        monitor.start(wav, ["volume=-6dB"], reference=["anull"])
        deadline = time.monotonic() + 60
        while monitor.analyzed_until < 299.5 and time.monotonic() < deadline:
            time.sleep(0.05)
        stored = sum(p.stat().st_size for p in scratch.iterdir())
        sample = monitor.sample_at(299.0)
    finally:
        monitor.stop()
    assert sample is not None and sample.out_peak_l is not None and sample.ref_rms is not None
    # Only POSIX has FIFOs. Without os.mkfifo (Windows) ffmpeg writes the readings to
    # files by design, so there the guarantee is that stop() removes them.
    if hasattr(os, "mkfifo"):
        assert stored < 4096, f"{stored} bytes left in the temp dir"
    assert not scratch.exists()


def test_without_fifos_the_reading_files_stay_bounded(tmp_path, monkeypatch):
    """#9836: with no FIFOs (Windows) the readings are files; they must not pile up."""
    import shutil
    import subprocess
    import time
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    wav = tmp_path / "long.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=300:sample_rate=44100",
                    str(wav)], check=True, timeout=60)
    scratch = tmp_path / "cast-mon-z"
    scratch.mkdir()
    cap = 512 * 1024
    monkeypatch.setattr(audio_monitor.tempfile, "mkdtemp", lambda prefix="": str(scratch))
    monkeypatch.setattr(audio_monitor, "_open_pipe", lambda path: None)
    monkeypatch.setattr(audio_monitor, "_MAX_SCRATCH_BYTES", cap)
    monitor = AudioMonitor()
    largest = 0
    try:
        monitor.start(wav, ["volume=-6dB"], reference=["anull"])
        deadline = time.monotonic() + 60
        while monitor.analyzed_until < 299.5 and time.monotonic() < deadline:
            stored = 0
            for path in scratch.iterdir():
                try:
                    stored += path.stat().st_size
                except FileNotFoundError:
                    pass
            largest = max(largest, stored)
            time.sleep(0.005)
        times = list(monitor._times)
        segments = monitor._segment
    finally:
        monitor.stop()
    assert segments >= 2 and times[-1] >= 299.5, (segments, times[-1:])
    steps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert 0 < min(steps) and max(steps) < 0.2, (min(steps), max(steps))  # no gap at a seam
    assert largest < 4 * cap, f"{largest} bytes of readings on disk"
    assert not scratch.exists()


def test_stopping_mid_analysis_is_prompt_and_leaves_nothing(tmp_path, monkeypatch):
    """#9836: a decoder blocked on an unread pipe must not stall stop()."""
    import shutil
    import time
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    scratch = tmp_path / "cast-mon-y"
    scratch.mkdir()
    monkeypatch.setattr(audio_monitor.tempfile, "mkdtemp", lambda prefix="": str(scratch))
    wav = tmp_path / "long.wav"
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=900:sample_rate=44100",
                    str(wav)], check=True, timeout=60)
    monitor = AudioMonitor()
    monitor.start(wav, [])
    proc = monitor._proc
    assert proc is not None
    deadline = time.monotonic() + 30
    while monitor.analyzed_until <= 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    began = time.monotonic()
    monitor.stop()
    assert time.monotonic() - began < 1.5
    assert proc.poll() is not None and not scratch.exists()


def test_quieter_astats_reports_the_same_readings_as_the_full_one(tmp_path):
    """#9836: trimming unused astats keys leaves every parsed record identical."""
    import shutil
    import subprocess
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    records = []
    for index, astats in enumerate(("astats=metadata=1:reset=1", audio_monitor._ASTATS)):
        target = tmp_path / f"{index}.txt"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=2:seed=1:amplitude=0.5",
                        "-af", f"aformat=channel_layouts=stereo,asetnsamples=4096,{astats},"
                        f"ametadata=mode=print:file={audio_monitor._filter_path(target)}",
                        "-f", "null", "-"], check=True, timeout=60)
        reader = audio_monitor._Reader(target)
        while reader.poll():
            pass
        reader.finish()
        reader.close()
        records.append(reader.records)
    assert records[0] == records[1] and set(records[0][0]) == {"pts", "rms", "peak", "l", "r", "pl", "pr"}
