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
import portal_local_probe
import sparse_file

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="FFmpeg required")
needs_linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prlimit is Linux only")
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
