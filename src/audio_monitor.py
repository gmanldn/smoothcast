"""Live input/output level + dialogue gain-reduction data for Cast Control.

Decodes the source audio in a fast background pass and measures, per short
window, the level *before* and *after* the dialogue/night filter chain (via
``astats`` metadata). Because both branches run in one fast decode they emit
identical ``pts_time`` streams, so windows are aligned by index and the UI can
look up the levels for whatever the playback position currently is. This makes
the DJM-style level + "pump" (gain-reduction) meters stay perfectly in step with
playback without a fragile real-time tap.

``dynaudnorm`` buffers several seconds of audio internally, so a real-time
post-chain tap is impossible; decoding to completion sidesteps that entirely.

This is observational only: it opens the media file read-only in a separate
process and never touches the HLS/cast pipeline. If it fails for any reason the
caller simply keeps a "no data" state; playback is unaffected.
"""
from __future__ import annotations

import array
import bisect
import math
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from audio_monitor_reader import (  # noqa: F401 - part of this module's interface
    FLOOR_DB, _MAX_PENDING_BYTES, _MAX_READ_BYTES, _Reader, _db,
)
import media_tools
import process_identity
import task_runtime

# 4096 samples per window ~= 93 ms at 44.1 kHz: responsive without exploding the
# window count on multi-hour sources.
_WINDOW = 4096
_STDERR_TAIL_BYTES = 4096
_STDERR_TAIL_LINES = 20
# Only what ``_KEYS`` reads: astats otherwise prints dozens of unused lines per window.
_ASTATS = ("astats=metadata=1:reset=1:measure_perchannel=Peak_level+RMS_level:"
           "measure_overall=Peak_level+RMS_level")
# Without FIFOs (Windows) the readings are files. Past this much the decoder is
# restarted where the analysis got to, and the consumed files are removed (#9836).
_MAX_SCRATCH_BYTES = 8 * 1024 * 1024


@dataclass
class LevelSample:
    """One analysis window: source level vs processed level, in dBFS."""

    in_rms: float
    out_rms: float
    in_peak: float
    out_peak: float
    in_l: float
    in_r: float
    out_l: float
    out_r: float
    # Per-channel output sample peaks (dBFS); None when astats did not report them.
    out_peak_l: float | None = None
    out_peak_r: float | None = None
    # RMS of the chain with its dynamics stages bypassed (static gains kept); None without one.
    ref_rms: float | None = None

    @property
    def gain_db(self) -> float:
        """Applied gain (out - in): >0 lifts quiet, <0 pulls loud down."""
        return self.out_rms - self.in_rms


class _Pipe:
    """The reading end of a metadata FIFO: nothing is ever stored in the temp dir."""

    def __init__(self, path: pathlib.Path) -> None:
        os.mkfifo(path, 0o600)
        # Non-blocking and opened before ffmpeg starts, so neither side waits to open.
        self._fd: int | None = os.open(path, os.O_RDONLY | os.O_NONBLOCK)

    def read(self, size: int) -> str:
        if self._fd is None:
            return ""
        try:
            return os.read(self._fd, size).decode("ascii", "replace")
        except OSError:  # nothing written yet, or closed by stop()
            return ""

    def close(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)


def _open_pipe(path: pathlib.Path) -> _Pipe | None:
    """A FIFO reader, or None where there are none (Windows): ffmpeg then writes a file."""
    if not hasattr(os, "mkfifo"):
        return None
    try:
        return _Pipe(path)
    except OSError:
        return None


def _filter_path(path) -> str:
    """A file path as a filtergraph option value that ffmpeg parses back verbatim.

    A Windows path such as ``C:\\Users\\x\\in.txt`` has a drive colon (the option
    separator) and backslashes (the escape character). Backslashes become ``/``, then
    the value is escaped for the option parser and again for the graph parser (ffmpeg
    filtering syntax, "Notes on filtergraph escaping"). A plain POSIX path is unchanged.
    """
    text = str(path).replace("\\", "/")
    for special in ("\\", "'", ":"):
        text = text.replace(special, "\\" + special)
    for special in ("\\", "'", "[", "]", ",", ";"):
        text = text.replace(special, "\\" + special)
    return text


class AudioMonitor:
    """Measure source vs processed loudness for the live meters.

    Typical use: ``mon = AudioMonitor(); mon.start(path, chain, offset=off)`` then
    each UI frame call ``mon.sample_at(playback_position)`` which returns the
    :class:`LevelSample` for that instant (or ``None`` before the fast decode has
    reached that point). Call ``mon.stop()`` when playback stops.
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._scope: task_runtime.Scope | None = None
        self._rin: _Reader | None = None
        self._rout: _Reader | None = None
        self._rref: _Reader | None = None
        self._dir: pathlib.Path | None = None
        self._kill_tree: Callable[[int], bool] | None = None  # Windows only
        self._lock = threading.Lock()
        self._offset = 0.0
        self._shift = 0.0  # how far past ``_offset`` the running decoder began
        self._segment = 0
        self._scratch: list[pathlib.Path] = []  # reading files; empty when they are FIFOs
        self._request: tuple = ()
        self._proc_lock = threading.Lock()  # a restart must not race stop()
        self._stderr_file: pathlib.Path | None = None
        self._stderr_tail = ""
        # Parallel arrays indexed by window; absolute time in ``_times``.
        self._times: array.array = array.array("d")
        self._in_l: array.array = array.array("f")
        self._in_r: array.array = array.array("f")
        self._out_l: array.array = array.array("f")
        self._out_r: array.array = array.array("f")
        self._in_rms: array.array = array.array("f")
        self._out_rms: array.array = array.array("f")
        self._in_peak: array.array = array.array("f")
        self._out_peak: array.array = array.array("f")
        self._out_pl: array.array = array.array("f")
        self._out_pr: array.array = array.array("f")
        self._ref_rms: array.array = array.array("f")

    # ---- lifecycle ----

    def start(self, media_path, chain, *, offset: float = 0.0, audio_track_index: int = 0,
              reference=None, input_args: tuple[str, ...] = ()) -> None:
        """``reference`` is ``chain`` with dynamics bypassed; measuring it gives real gain reduction."""
        self.stop()
        if os.name == "nt":  # imported here, not in stop(), which has to be prompt
            from streamer import _kill_windows_tree
            self._kill_tree = _kill_windows_tree
        self._offset = max(0.0, offset)
        for seq in (self._times, self._in_l, self._in_r, self._out_l, self._out_r,
                    self._in_rms, self._out_rms, self._in_peak, self._out_peak, self._out_pl, self._out_pr,
                    self._ref_rms):
            del seq[:]
        self._dir = pathlib.Path(tempfile.mkdtemp(prefix="cast-mon-"))
        self._request = (media_path, chain, reference, audio_track_index, input_args)
        self._segment = 0
        self._stderr_tail = ""
        if not self._launch(self._offset):
            return
        runtime = task_runtime.shared()
        scope = runtime.scope()
        self._scope = scope
        self._thread = runtime.spawn_daemon(
            "audio-monitor", scope, self._pump, thread_name="audio-monitor",
        )
        if self._thread is None:
            self.stop()

    def _launch(self, position: float) -> bool:
        """Start one decoder at ``position`` seconds, with fresh readers."""
        media_path, chain, reference, audio_track_index, input_args = self._request
        directory = self._dir
        assert directory is not None
        self._shift = position - self._offset
        tag = self._segment or ""
        in_path = directory / f"in{tag}.txt"
        out_path = directory / f"out{tag}.txt"
        ref_path = directory / f"ref{tag}.txt"
        paths = (in_path, out_path, *(() if reference is None else (ref_path,)))
        pipes: list[_Pipe | None] = []
        try:
            chain_str = ",".join(chain) if chain else "anull"
            # Split the decoded stereo stream: [a] measures the untouched source,
            # [b] measures the same audio after the dialogue/night chain. asetnsamples
            # gives both branches identical windowing so their records align 1:1.
            track = audio_track_index if type(audio_track_index) is int and audio_track_index >= 0 else 0
            filter_complex = (
                f"[0:a:{track}]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"asplit={2 if reference is None else 3}[a][b]{'' if reference is None else '[c]'};"
                f"[a]asetnsamples={_WINDOW},{_ASTATS},"
                f"ametadata=mode=print:file={_filter_path(in_path)}:direct=1[o1];"
                f"[b]{chain_str},asetnsamples={_WINDOW},{_ASTATS},"
                f"ametadata=mode=print:file={_filter_path(out_path)}:direct=1[o2]"
            )
            if reference is not None:
                filter_complex += (
                    f";[c]{','.join(reference) or 'anull'},asetnsamples={_WINDOW},{_ASTATS},"
                    f"ametadata=mode=print:file={_filter_path(ref_path)}:direct=1[o3]")
            args = [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-vn"]
            if position > 0:
                args += ["-ss", f"{position:.3f}"]
            args += [
                *input_args, "-i", str(media_path),
                "-filter_complex", filter_complex,
                "-map", "[o1]", "-map", "[o2]",
                *([] if reference is None else ["-map", "[o3]"]), "-f", "null", "-",
            ]
            pipes = [_open_pipe(path) for path in paths]
            self._stderr_file = directory / "err.txt"
            try:
                with open(self._stderr_file, "wb") as err:
                    self._proc = subprocess.Popen(
                        args, stdout=subprocess.DEVNULL, stderr=err,
                        env=process_identity.tagged_environment("monitor"),
                    )
            except (OSError, ValueError):  # ValueError: a path Popen refuses (embedded NUL)
                for pipe in filter(None, pipes):
                    pipe.close()
                self._cleanup()
                return False
        except BaseException:  # noqa: BLE001 - release the partial monitor then re-raise
            for pipe in filter(None, pipes):
                pipe.close()
            self._cleanup()
            raise
        self._rin = _Reader(in_path, pipes[0])
        self._rout = _Reader(out_path, pipes[1])
        self._rref = None if reference is None else _Reader(ref_path, pipes[2])
        self._scratch = [path for path, pipe in zip(paths, pipes) if pipe is None]
        return True

    def _scratch_full(self) -> bool:
        total = 0
        for path in self._scratch:
            try:
                total += path.stat().st_size
            except OSError:  # not created yet
                pass
        return total > _MAX_SCRATCH_BYTES

    def _restart(self, scope: task_runtime.Scope, segment_windows: int) -> bool:
        """Drop the consumed files and decode on from the last paired window."""
        if len(self._times) - segment_windows < 2:
            return False  # no progress: restarting would repeat the same work for ever
        for reader in (self._rin, self._rout, self._rref):
            if reader is not None:
                reader.close()
        for path in self._scratch:
            try:
                path.unlink(missing_ok=True)
            except OSError:  # still held open on Windows; stop() removes the directory
                pass
        with self._proc_lock:
            if scope.cancelled:
                return False
            self._segment += 1
            return self._launch(2 * self._times[-1] - self._times[-2])  # end of that window

    def _pump(self, scope: task_runtime.Scope) -> None:
        try:
            full = False  # this decoder was ended because its files reached the bound
            segment_windows = 0
            while not scope.cancelled:
                proc = self._proc
                if not full and proc is not None and proc.poll() is None and self._scratch_full():
                    full = True
                    self._end_decoder(proc)
                done = proc is not None and proc.poll() is not None
                read_in = self._rin.poll() if self._rin is not None else False
                read_out = self._rout.poll() if self._rout is not None else False
                read_ref = self._rref.poll() if self._rref is not None else False
                self._pair()
                if done:
                    # A fast decoder can exit with many chunks still unread.
                    # Pair each bounded batch and check cancellation on every
                    # iteration; only finalise records after both reach EOF.
                    if read_in or read_out or read_ref:
                        continue
                    if full:  # the killed decoder's last record may be cut short
                        if not self._restart(scope, segment_windows):
                            return
                        full, segment_windows = False, len(self._times)
                        continue
                    if self._rin is not None:
                        self._rin.finish()
                    if self._rout is not None:
                        self._rout.finish()
                    if self._rref is not None:
                        self._rref.finish()
                    self._pair()
                    return
                # A full pipe stalls the decoder: barely pause while data is flowing.
                scope.wait(0.002 if read_in or read_out or read_ref else 0.05)
        except Exception:  # noqa: BLE001 - the meter is best-effort and must never break playback
            return

    def _pair(self) -> None:
        rin = self._rin.records if self._rin else []
        rout = self._rout.records if self._rout else []
        rref = self._rref.records if self._rref else None
        total = min(len(rin), len(rout), *(() if rref is None else (len(rref),)))
        if not total:
            return
        with self._lock:
            for i in range(total):
                src = rin[i]
                dst = rout[i]
                self._times.append(src.get("pts", 0.0) + self._offset + self._shift)
                self._in_l.append(src.get("l", FLOOR_DB))
                self._in_r.append(src.get("r", FLOOR_DB))
                self._in_rms.append(src.get("rms", FLOOR_DB))
                self._in_peak.append(src.get("peak", FLOOR_DB))
                self._out_l.append(dst.get("l", FLOOR_DB))
                self._out_r.append(dst.get("r", FLOOR_DB))
                self._out_rms.append(dst.get("rms", FLOOR_DB))
                self._out_peak.append(dst.get("peak", FLOOR_DB))
                # NaN marks "not reported" so the compact array stays typed.
                self._out_pl.append(dst.get("pl", math.nan))
                self._out_pr.append(dst.get("pr", math.nan))
                self._ref_rms.append(math.nan if rref is None else rref[i].get("rms", FLOOR_DB))
            # Each record is now represented by compact arrays. Keeping both
            # branches' original dictionaries for an entire film wastes RAM.
            # Leave only unmatched frames for the next incremental pass.
            del rin[:total]
            del rout[:total]
            if rref is not None:
                del rref[:total]

    def _end_decoder(self, proc: subprocess.Popen) -> None:
        """Kill a decoder and wait, so that its files can be removed."""
        if self._kill_tree is None or not self._kill_tree(proc.pid):
            try:
                proc.kill()
            except OSError:  # already exiting
                pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    # ---- query ----

    def sample_at(self, position: float) -> LevelSample | None:
        """Return the analysed window covering ``position`` (absolute seconds)."""
        with self._lock:
            n = len(self._times)
            if n == 0:
                return None
            if position < self._offset - 0.05:
                return None
            idx = bisect.bisect_right(self._times, position) - 1
            if idx < 0:
                # The first decoded frame can start a little after offset.
                if position < self._times[0] - 0.05:
                    return None
                idx = 0
            # A window is valid only for its own short time interval.
            # Never replay the last analysed sample after a long seek: the
            # meter must report no data until the background decoder catches
            # up. Derive window width from adjacent PTS values where possible.
            width = (self._times[idx + 1] - self._times[idx]
                     if idx + 1 < n else
                     self._times[-1] - self._times[-2] if n > 1
                     else 0.1)
            width = max(0.02, min(0.5, width))
            if position >= self._times[idx] + width:
                return None
            return LevelSample(
                in_rms=self._in_rms[idx], out_rms=self._out_rms[idx],
                in_peak=self._in_peak[idx], out_peak=self._out_peak[idx],
                in_l=self._in_l[idx], in_r=self._in_r[idx],
                out_l=self._out_l[idx], out_r=self._out_r[idx],
                out_peak_l=self._channel_peak(self._out_pl, idx),
                out_peak_r=self._channel_peak(self._out_pr, idx),
                ref_rms=self._channel_peak(self._ref_rms, idx),
            )

    def series(self, position: float, step: float, count: int) -> list[LevelSample]:
        """Samples from ``position`` every ``step`` seconds, up to the first unanalysed one."""
        out: list[LevelSample] = []
        for index in range(count):
            sample = self.sample_at(position + index * step)
            if sample is None:
                break
            out.append(sample)
        return out

    @staticmethod
    def _channel_peak(values: array.array, idx: int) -> float | None:
        """The per-channel peak at ``idx``, or None when astats did not report it."""
        return values[idx] if idx < len(values) and not math.isnan(values[idx]) else None

    @property
    def analyzed_until(self) -> float:
        with self._lock:
            return self._times[-1] if self._times else self._offset

    @property
    def started(self) -> bool:
        return self._proc is not None or self._thread is not None

    def stop(self) -> None:
        if self._scope is not None:
            self._scope.cancel()
            self._scope = None
        with self._proc_lock:  # any restart has finished, or sees the cancellation
            proc = self._proc
        running = proc is not None and proc.poll() is None
        if proc is not None and running:
            # Chocolatey's ffmpeg is a shim: ending it alone leaves the real decoder
            # running and holding the scratch files open (#9887).
            if self._kill_tree is None or not self._kill_tree(proc.pid):
                try:
                    proc.terminate()
                except OSError:  # Windows refuses a process that is already exiting
                    pass
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        for reader in (self._rin, self._rout, self._rref):
            if reader is not None:
                reader.close()
        self._rin = self._rout = self._rref = None
        if proc is not None and running:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._proc = None
        self._cleanup()

    def stderr_tail(self) -> str:
        """Last few lines of the analyser's stderr (diagnostics only; kept after stop)."""
        self._capture_stderr()
        return self._stderr_tail

    def _capture_stderr(self) -> None:
        path = self._stderr_file
        if path is None:
            return
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - _STDERR_TAIL_BYTES))
                raw = fh.read()
        except OSError:
            return
        lines = raw.decode("utf-8", "replace").splitlines()[-_STDERR_TAIL_LINES:]
        self._stderr_tail = "\n".join(lines)

    def _cleanup(self) -> None:
        self._capture_stderr()
        self._stderr_file = None
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
            for _ in range(10):  # Windows releases a killed decoder's files a moment later
                if os.name != "nt" or not self._dir.exists():
                    break
                time.sleep(0.05)
                shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None
