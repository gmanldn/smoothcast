"""#10331: ffprobe's memory is bounded on untrusted media, and real files still probe."""
from __future__ import annotations

from pathlib import Path
import shutil
import struct
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition
import media_probe_runner as mpr
import media_tools
import pid_probe
import portal_local_probe
import process_memory
import sparse_file

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="FFmpeg required")
needs_linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prlimit is Linux only")
needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows only")
BLOCK = str(media_tools.PROBE_BLOCK_BYTES)


@pytest.fixture
def small_limits(monkeypatch):
    """Limits scaled down so the test itself stays small."""
    monkeypatch.setattr(media_tools, "PROBE_BLOCK_BYTES", 16 * 1024 * 1024)
    monkeypatch.setattr(media_tools, "PROBE_MEMORY_BASE", 128 * 1024 * 1024)


def _sample(path: Path) -> Path:
    """An untrusted-media sample just over the scaled-down limits."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", "aac", str(path)], check=True, timeout=60)
    data = bytearray(path.read_bytes())
    for tag, values in ((b"stsz", (1, 2 ** 20)), (b"stts", (1, 2 ** 20, 2)),
                        (b"stsc", (1, 1, 2 ** 20, 1)), (b"stco", (1,))):
        struct.pack_into(f">{len(values)}I", data, data.index(tag) + 8, *values)
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("argv,at", [
    (["ffprobe", "-v", "error", "f"], 1), (["/usr/bin/ffprobe", "f"], 1),
    (["C:\\App\\ffmpeg\\ffprobe.exe", "f"], 1), (["/x/launcher", "/usr/bin/ffprobe", "f"], 2)])
def test_every_ffprobe_command_gets_the_allocation_limit(argv, at):
    assert media_tools.limited_probe(argv) == [*argv[:at], "-max_alloc", BLOCK, *argv[at:]]
    assert media_tools.limited_probe(["python3", "ffprobe-notes.txt"]) == ["python3", "ffprobe-notes.txt"]


@needs_linux
def test_the_running_child_and_what_it_starts_have_the_memory_limit():
    import resource
    code = ("import resource,subprocess,sys,time;time.sleep(.3);"
            "subprocess.run([sys.executable,'-c','import resource;print(resource.getrlimit(resource.RLIMIT_DATA))'])")
    done = mpr._ffprobe_cancellable([sys.executable, "-c", code], threading.Event())
    assert done.stdout.strip() == str((media_tools.PROBE_MEMORY_MOST,) * 2)
    assert resource.getrlimit(resource.RLIMIT_DATA)[0] != media_tools.PROBE_MEMORY_MOST, "only the child is limited"


def test_a_finished_or_unknown_child_is_not_an_error():
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    assert media_tools.limit_memory(done, 1 << 30) is False
    assert media_tools.limit_memory(object(), 1 << 30) is False


# Takes memory in 4 KB pieces, which no limit on one allocation notices, and writes down each megabyte.
# It gives up at 1 GB, so that a missing limit fails a test and not the computer.
GROW = """
import sys
log = open(sys.argv[1], "a", buffering=1)
log.write("start\\n")
kept = []
for megabyte in range(1, 1025):
    kept.append([bytes(bytearray([1]) * 4096) for _ in range(256)])
    log.write(f"{megabyte}\\n")
"""
LIMIT_MB = 128


@pytest.fixture
def growing(tmp_path, monkeypatch):
    """The command of a program that grows without end, with the limits every probe of it gets."""
    for name in ("PROBE_MEMORY_BASE", "PROBE_MEMORY_MOST"):
        monkeypatch.setattr(media_tools, name, LIMIT_MB * 1024 * 1024)
    return [sys.executable, "-c", GROW, str(tmp_path / "grown.txt")]


def _stopped(command) -> None:
    lines = Path(command[-1]).read_text().split()
    assert lines.count("start") == 1, "it is not tried again"
    assert 1 < len(lines), "it did run"
    # Linux and Windows refuse at the limit. macOS stops the program soon after: room for a busy test computer.
    most = 512 if sys.platform == "darwin" else LIMIT_MB
    assert int(lines[-1]) <= most, f"used {lines[-1]} MB with a limit of {LIMIT_MB} MB"


def test_many_small_allocations_are_stopped(growing):
    """#10331: only Linux had a limit on the whole process; each piece here is far below ``-max_alloc``."""
    done = mpr._ffprobe_cancellable(growing, threading.Event())
    _stopped(growing)
    assert done.returncode != 0


def test_a_program_that_the_probe_starts_is_stopped_too(growing):
    starter = "import subprocess,sys,time;time.sleep(.3);sys.exit(subprocess.run([sys.executable,*sys.argv[1:]]).returncode)"
    done = mpr._ffprobe_cancellable([sys.executable, "-c", starter, *growing[1:]], threading.Event())
    _stopped(growing)
    assert done.returncode != 0


def test_the_browser_route_stops_it_too(tmp_path, monkeypatch, growing):
    source = tmp_path / "film.mp4"
    source.write_bytes(b"x")
    monkeypatch.setattr(media_tools, "find_media_tool", lambda _name: sys.executable)
    monkeypatch.setattr(portal_local_probe, "command", lambda *_: growing)
    assert portal_local_probe.probe(source, portal_local_probe.worker._generation(source)) == {}
    _stopped(growing)


def test_a_program_stopped_for_its_memory_gives_the_same_words_everywhere(tmp_path, monkeypatch, growing):
    monkeypatch.setattr(media_tools, "limited_probe", lambda _args: growing)
    with pytest.raises(mpr.StreamPreparationError) as caught:
        mpr._run_ffprobe_json(str(tmp_path / "film.mp4"), cancel=None)
    assert (str(caught.value), caught.value.code) == ("ffprobe could not read this file", "media.probe_failed")
    _stopped(growing)


@needs_windows
def test_windows_limits_a_program_that_is_in_a_job_already_but_leaves_the_launcher_alone():
    wait = [sys.executable, "-c", "import time;time.sleep(60)"]
    plain, launched = subprocess.Popen(wait), subprocess.Popen([*wait, "ffprobe.exe", "film.mkv"])
    try:
        assert media_tools.limit_memory(plain, 1 << 30) and media_tools.limit_memory(plain, 1 << 29)
        assert media_tools.limit_memory(launched, 1 << 30) is False, "it has a job of its own"
    finally:
        for proc in (plain, launched):
            proc.kill()
            proc.wait()


@needs_windows
def test_windows_ends_the_probe_with_smoothcast():
    """Nothing is left behind when SmoothCast is ended before it can stop the probe itself."""
    owner = ("import os,subprocess,sys;sys.path.insert(0,sys.argv[1]);import media_tools;"
             "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],stdout=subprocess.DEVNULL);"
             "media_tools.limit_memory(child,1<<30);print(child.pid,flush=True);os._exit(0)")
    source = str(Path(media_tools.__file__).parent)
    child = int(subprocess.run([sys.executable, "-c", owner, source], capture_output=True, text=True,
                               check=True, timeout=30).stdout)
    until = time.monotonic() + 10
    while pid_probe.alive(child) and time.monotonic() < until:
        time.sleep(0.05)
    assert not pid_probe.alive(child)


@pytest.mark.parametrize("name", ["ffprobe", "/usr/bin/ffprobe", r"C:\tools\ffprobe.exe", r"C:\tools\ffprobe.EXE"])
def test_every_name_for_ffprobe_gets_the_limit(name):
    """Windows finds the program on PATH as ``ffprobe.EXE``."""
    assert "-max_alloc" in media_tools.limited_probe(["launcher", name, "film.mkv"])


def test_the_memory_limit_follows_the_file_size(tmp_path):
    small, large = tmp_path / "small.mp4", tmp_path / "large.mp4"
    small.write_bytes(b"x")
    with large.open("wb") as handle:
        sparse_file.extend(handle, 4 * 1024 ** 3)
    assert media_tools.probe_memory(str(small)) == media_tools.PROBE_MEMORY_BASE + 16
    assert media_tools.probe_memory("file:" + str(large)) == media_tools.PROBE_MEMORY_MOST
    assert media_tools.probe_memory("http://127.0.0.1/film") == media_tools.PROBE_MEMORY_MOST


@needs_ffmpeg
def test_untrusted_media_over_the_limit_is_a_plain_refusal(tmp_path, small_limits):
    source = _sample(tmp_path / "sample.mp4")
    with pytest.raises(mpr.StreamPreparationError) as caught:
        mpr._run_ffprobe_json(str(source), cancel=None)
    assert str(caught.value) == "This file can't be read. It may be damaged."
    assert caught.value.code == "media.probe_failed"
    assert source.exists(), "a file is only read, never removed"


@needs_ffmpeg
def test_the_browser_route_probe_does_not_accept_it_either(tmp_path, small_limits):
    source = _sample(tmp_path / "sample.mp4")
    generation = portal_local_probe.worker._generation(source)
    assert portal_local_probe.probe(source, generation) == {}


def test_long_honest_files_are_not_refused():
    frames = {"nb_frames": "5000000", "start_time": "0.000000"}
    mpr.check_index({"streams": [frames] * 12})
    mpr.check_index({"streams": [{"nb_frames": "2000000000", "start_time": "0.000000"}]})  # uncompressed audio
    mpr.check_index({"streams": [{"nb_frames": "400000"}, {"codec_type": "subtitle"}]})
    mpr.check_index({})


def test_a_five_hour_film_with_truehd_sound_fits_one_allocation():
    """TrueHD has 1,200 frames a second; from 2 h 35 min such a good MP4 was refused as damaged (#8238)."""
    assert 5 * 3600 * 1200 * mpr._INDEX_ENTRY_BYTES <= media_tools.PROBE_BLOCK_BYTES


@pytest.mark.skipif(sys.platform.startswith("linux"), reason="Linux counts less for the same film")
def test_the_same_film_has_room_where_it_needs_more_memory():
    """macOS counted 1,043 MB for five hours of TrueHD in an MP4, over the 1 GB that is enough on Linux."""
    assert media_tools.PROBE_MEMORY_MOST >= 1.4 * 1043 * 1024 ** 2


def test_macos_ends_a_program_at_its_limit_where_the_system_can(monkeypatch):
    film = [sys.executable, "film.mkv"]
    monkeypatch.setattr(process_memory, "_taskpolicy_limits", lambda: True)
    assert process_memory.mac_command(film, 256 * 1024 ** 2) == ["/usr/sbin/taskpolicy", "-m", "256", *film]
    missing = ["no-such-ffprobe", "film.mkv"]
    assert process_memory.mac_command(missing, 1 << 28) == missing, "a missing program is still named as missing"
    monkeypatch.setattr(process_memory, "_taskpolicy_limits", lambda: False)
    assert process_memory.mac_command(film, 1 << 28) == film


def test_a_part_read_index_is_refused_below_the_allocation_limit():
    """A small file has less memory in all than one allocation allows, so both limits count."""
    frames = media_tools.PROBE_MEMORY_BASE // mpr._INDEX_ENTRY_BYTES + 1
    assert frames * mpr._INDEX_ENTRY_BYTES < media_tools.PROBE_BLOCK_BYTES
    with pytest.raises(mpr.StreamPreparationError):
        mpr.check_index({"streams": [{"nb_frames": str(frames)}]})


@needs_ffmpeg
@pytest.mark.parametrize("room,read", [(1.01, True), (0.99, False)])
def test_one_allocation_holds_a_tracks_index(tmp_path, monkeypatch, room, read):
    """Ties the 24 bytes a frame, which the limit is worked out from, to the FFmpeg in use."""
    source = _sample(tmp_path / "sample.mp4")  # 2 ** 20 frames
    monkeypatch.setattr(media_tools, "PROBE_BLOCK_BYTES", int(2 ** 20 * mpr._INDEX_ENTRY_BYTES * room))
    if read:
        assert mpr._run_ffprobe_json(str(source), cancel=None)["streams"][0]["nb_frames"] == str(2 ** 20)
    else:
        with pytest.raises(mpr.StreamPreparationError, match="can't be read"):
            mpr._run_ffprobe_json(str(source), cancel=None)


def _verify(tmp_path, monkeypatch, code, cancelled=lambda: False):
    """The download check on its own, with a small program in place of the launcher."""
    launcher = tmp_path / "launcher.py"
    launcher.write_text(code)
    monkeypatch.setattr(link_acquisition, "_VERIFY_OUTPUT", 64 * 1024)
    provider = link_acquisition.CommandProvider(("magnet",))
    provider.launcher, provider.probe = sys.executable, str(launcher)
    started = time.monotonic()
    try:
        return provider._verify_media(tmp_path / "film.mp4", tmp_path, cancelled), time.monotonic() - started
    except link_acquisition.LinkError as error:
        return error, time.monotonic() - started


def test_the_download_check_bounds_output_and_cancels_at_once(tmp_path, monkeypatch):
    flood = "import sys\nwhile True: sys.stdout.write('x' * 65536)\n"
    error, took = _verify(tmp_path, monkeypatch, flood)
    assert error.status == 422 and "could not be verified" in str(error) and took < 10
    began = time.monotonic()
    hang = "import time\ntime.sleep(60)\n"
    error, took = _verify(tmp_path, monkeypatch, hang, lambda: time.monotonic() - began > 0.5)
    assert error.status == 409 and took < 5
    accepted, _ = _verify(tmp_path, monkeypatch, "print('{\"streams\": [{\"codec_type\": \"video\"}]}')\n")
    assert accepted is None
    for text in ("not json", "[]", "[" * 60_000):
        error, _ = _verify(tmp_path, monkeypatch, f"print({text!r})\n")
        assert error.status == 422 and str(error) == mpr.UNREADABLE, text[:20]
    error, _ = _verify(tmp_path, monkeypatch, "print('{\"streams\": [{\"codec_type\": \"data\"}]}')\n")
    assert error.status == 422 and "no readable audio or video" in str(error)
    big = '{"streams": [{"codec_type": "video", "nb_frames": "900000000"}]}'
    error, _ = _verify(tmp_path, monkeypatch, f"print({big!r})\n")
    assert error.status == 422 and str(error) == mpr.UNREADABLE


def test_download_rejects_excessively_nested_probe_json(tmp_path, monkeypatch):
    """A readable stream is not enough if the probe response exceeds the shape budget."""
    nested = "[" * (mpr.MAX_JSON_DEPTH + 1) + "0" + "]" * (mpr.MAX_JSON_DEPTH + 1)
    response = '{"streams":[{"codec_type":"video"}],"extra":' + nested + "}"
    error, _ = _verify(tmp_path, monkeypatch, f"print({response!r})\n")
    assert isinstance(error, link_acquisition.LinkError)
    assert error.status == 422 and str(error) == mpr.UNREADABLE
