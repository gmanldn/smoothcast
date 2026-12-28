"""Real FFprobe and owned-descendant evidence for the bounded probe runner (#8238).

Synthetic media only; no network, receiver or GUI. Skips without FFmpeg.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import media_probe_runner as mpr

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="FFmpeg required")


def _make(path: Path, *extra: str, audio_tracks: int = 1) -> Path:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
           "testsrc2=size=64x48:rate=10:duration=1"]
    for _ in range(audio_tracks):
        cmd += ["-f", "lavfi", "-i", "sine=duration=1"]
    cmd += ["-map", "0:v"] + [a for i in range(audio_tracks) for a in ("-map", f"{i + 1}:a")]
    cmd += list(extra) + [str(path)]
    subprocess.run(cmd, check=True, timeout=60)
    return path


@needs_ffmpeg
@pytest.mark.parametrize("name", ["a.mp4", "a.mkv"])
def test_valid_synthetic_media_probes_with_duration_and_tracks(tmp_path, name):
    data = mpr._run_ffprobe_json(str(_make(tmp_path / name)), cancel=None)
    kinds = sorted(s["codec_type"] for s in data["streams"])
    assert kinds == ["audio", "video"]
    assert 0.5 < float(data["format"]["duration"]) < 2


@needs_ffmpeg
def test_many_streams_and_chapters_are_not_truncated(tmp_path):
    meta = tmp_path / "chapters.txt"
    meta.write_text(";FFMETADATA1\n" + "".join(
        f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={i * 10}\nEND={i * 10 + 9}\ntitle=c{i}\n"
        for i in range(60)))
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
           "testsrc2=size=64x48:rate=10:duration=1"]
    for _ in range(12):
        cmd += ["-f", "lavfi", "-i", "sine=duration=1"]
    cmd += ["-i", str(meta), "-map", "0:v"]
    for i in range(12):
        cmd += ["-map", f"{i + 1}:a"]
    cmd += ["-map_metadata", "13", "-map_chapters", "13", str(tmp_path / "m.mkv")]
    subprocess.run(cmd, check=True, timeout=60)
    data = mpr._run_ffprobe_json(str(tmp_path / "m.mkv"), cancel=None)
    assert len(data["streams"]) == 13 and len(data["chapters"]) == 60


@needs_ffmpeg
def test_unreadable_file_is_a_typed_failure_not_a_crash(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(os.urandom(4096))
    with pytest.raises(mpr.StreamError):
        mpr._run_ffprobe_json(str(bad), cancel=None)


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_owned_descendant_is_killed_and_nothing_else_is_touched(tmp_path):
    pidfile = tmp_path / "child.pid"
    code = ("import subprocess,sys,time;"
            f"c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            f"open({str(pidfile)!r},'w').write(str(c.pid));sys.stdout.write('{{}}');sys.stdout.flush();"
            "time.sleep(60)")
    bystander = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
    try:
        with pytest.raises(mpr.StreamPreparationError, match="timed out"):
            mpr._ffprobe_cancellable([sys.executable, "-c", code], threading.Event(), timeout=1.0)
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
                if Path(f"/proc/{pid}/stat").exists() and \
                        Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] == "Z":
                    break
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("owned descendant survived probe cleanup")
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc fd listing")
def test_repeated_floods_leak_no_fds_threads_or_unbounded_memory():
    """#8238 Ring2: flooding both streams past the caps leaves nothing behind."""
    import resource

    flood = ("import sys;b=b'x'*65536\n"
             "while True:\n sys.stdout.buffer.write(b);sys.stderr.buffer.write(b)\n")

    def census():
        return len(os.listdir("/proc/self/fd")), threading.active_count()

    def settled():
        # Two equal censuses 50 ms apart, bounded at 5 s; no fixed guess at how long teardown takes.
        deadline, last = time.monotonic() + 5.0, census()
        while time.monotonic() < deadline:
            time.sleep(0.05)
            now = census()
            if now == last:
                return now
            last = now
        return last

    def run():
        with pytest.raises(mpr.StreamPreparationError):
            mpr._ffprobe_cancellable([sys.executable, "-c", flood], threading.Event(),
                                     timeout=10.0, max_stdout=256 * 1024, max_stderr=16 * 1024)

    run()  # warm-up: lazy runtime threads and imports settle first
    fds0, threads0 = settled()
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started = time.monotonic()
    for _ in range(8):
        run()
    fds1, threads1 = settled()
    rss1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert fds1 <= fds0, f"fd leak {fds0}->{fds1}"
    assert threads1 <= threads0, f"thread leak {threads0}->{threads1}"
    assert (rss1 - rss0) < 64 * 1024, "peak RSS grew by more than 64 MiB (ru_maxrss KiB)"
    assert time.monotonic() - started < 40


@needs_ffmpeg
def test_a_file_that_is_still_arriving_probes_through_the_restricted_relay(tmp_path):
    """The room's own relay serves the file while its last part has not arrived yet."""
    from growing_file import Growing
    from growing_http import GrowingServer

    data = _make(tmp_path / "whole.mkv").read_bytes()
    part = Growing(str(tmp_path / "part.partial"), len(data), "id")
    server = GrowingServer(wait=5.0, stall=10.0)
    server.start()
    try:
        url = server.add(part)
        part.append(data[:len(data) // 2], 0, "id")
        rest = threading.Timer(0.5, part.append, (data[len(data) // 2:], len(data) // 2, "id"))
        rest.start()
        found = mpr._run_ffprobe_json(url, cancel=None, browser=True, suffix=".mkv")
        rest.join()
        assert sorted(s["codec_type"] for s in found["streams"]) == ["audio", "video"]
        assert 0.5 < float(found["format"]["duration"]) < 2
    finally:
        server.close()
