"""Scrub previews: nearest-frame lookup, keyframe-fast decode, per-frame hover."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from unittest import mock

import pytest

sys.path.insert(0, "src")

import screenshot  # noqa: E402

JPEG = b"\xff\xd8"


def test_nearest_ignores_other_films_generations_and_far_slots():
    cache = screenshot.SparseFrameCache()
    cache.put(cache.key("a.mkv", 1, 0, 0.0), b"\xff\xd8a")
    cache.put(cache.key("film.mkv", 2, 0, 20.0), b"\xff\xd8gen2")
    assert cache.nearest("film.mkv", 1, 0, 20.0) is None
    cache.put(cache.key("film.mkv", 1, 0, 10.0), b"\xff\xd8near")
    cache.put(cache.key("film.mkv", 1, 0, 40.0), b"\xff\xd8far")
    assert cache.nearest("film.mkv", 1, 0, 24.0) == (10.0, b"\xff\xd8near")
    assert cache.nearest("film.mkv", 1, 0, 1_000_000.0) is None
    assert cache.nearest("film.mkv", 1, 0, 11.0) == (10.0, b"\xff\xd8near")


@pytest.mark.parametrize("fast", [False, True])
def test_fast_preview_skips_the_accurate_seek_run_up(tmp_path, fast):
    movie = tmp_path / "film.mkv"
    movie.write_bytes(b"x")
    captured = {}

    def fake_run(command, **_kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0, JPEG + b"jpeg", b"")

    with mock.patch.object(screenshot.subprocess, "run", fake_run), \
         mock.patch.object(screenshot.media_tools, "resolve_media_tool", lambda _n: "ffmpeg"):
        assert screenshot.preview_frame(movie, 61.5, fast=fast).startswith(JPEG)
    command = captured["command"]
    assert ("-noaccurate_seek" in command) is fast
    if fast:
        assert command.index("-noaccurate_seek") < command.index("-ss") < command.index("-i")


def _decoded_frames(film, position, **options) -> tuple[int, bytes]:
    """Frames FFmpeg's video decoder produced for one preview, from its own closing report."""
    seen = []
    real = subprocess.run

    def verbose(command, **kwargs):
        command = ["verbose" if part == "error" else part for part in command]
        seen.append(real(command, **kwargs))
        return seen[-1]

    with mock.patch.object(screenshot.subprocess, "run", verbose):
        image = screenshot.preview_frame(film, position, **options)
    report = b"".join(result.stderr for result in seen).decode("utf-8", "replace")
    counts = re.findall(r"(\d+) frames decoded", report)
    assert counts, report[-600:]
    return max(map(int, counts)), image


@pytest.fixture(scope="module")
def stepped_film(tmp_path_factory):
    """12 s at 24 a second, a key picture every 2 s, and a grey level that rises at each one."""
    if not shutil.which("ffmpeg"):
        pytest.skip("needs FFmpeg")
    film = tmp_path_factory.mktemp("film") / "film.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi",
                    "-i", "nullsrc=size=64x36:rate=24,format=gray,geq=lum='30+30*floor(T/2)'",
                    "-t", "12", "-c:v", "libx264", "-g", "48", "-sc_threshold", "0", "-bf", "3",
                    "-pix_fmt", "yuv420p", str(film)], check=True, timeout=60)
    return film


@pytest.mark.parametrize("position", [0.0, 3.5, 7.9, 11.9])
def test_a_fast_preview_decodes_only_the_key_picture_it_shows(stepped_film, position):
    """A two-hour film has 1,440 of these, so pictures decoded for nothing cost an hour (#10725)."""
    decoded, image = _decoded_frames(stepped_film, position, fast=True)
    assert decoded == 1, f"{decoded} pictures decoded for the one at {position} s"
    grey = subprocess.run(["ffmpeg", "-v", "error", "-f", "mjpeg", "-i", "pipe:0", "-vf", "scale=1:1,format=gray",
                           "-f", "rawvideo", "pipe:1"], input=image, capture_output=True, check=True, timeout=30)
    wanted = 30 + 30 * (position // 2)
    assert abs(grey.stdout[0] - wanted) <= 8, f"grey {grey.stdout[0]} is not the part of the film at {position} s"


def test_a_fast_preview_still_answers_when_no_key_picture_is_marked(tmp_path):
    """Some recordings mark none after the first; the slower decode then finds the picture."""
    movie = tmp_path / "film.ts"
    movie.write_bytes(b"x")
    ran = []

    def fake_run(command, **_kwargs):
        ran.append(command)
        found = "nokey" not in command
        return subprocess.CompletedProcess(command, 0, JPEG + b"jpeg" if found else b"", b"")

    with mock.patch.object(screenshot.subprocess, "run", fake_run):
        assert screenshot.preview_frame(movie, 61.5, fast=True) == JPEG + b"jpeg"
    assert len(ran) == 2


@pytest.mark.parametrize("fast", [False, True])
def test_only_a_fast_preview_uses_one_decoder_thread(tmp_path, fast):
    movie = tmp_path / "film.mkv"
    movie.write_bytes(b"x")
    ran = []

    def fake_run(command, **_kwargs):
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, JPEG + b"jpeg", b"")

    with mock.patch.object(screenshot.subprocess, "run", fake_run):
        screenshot.preview_frame(movie, 61.5, fast=fast)
    before_input = ran[0][:ran[0].index("-i")]
    assert ("-threads" in before_input) is fast



class FakeFrames:
    """A manual main loop: scheduled callbacks run only when told to."""

    def __init__(self):
        self.timers: dict[int, tuple[int, object]] = {}
        self.next_id = 1

    def schedule(self, delay, fn):
        self.timers[self.next_id] = (delay, fn)
        self.next_id += 1
        return self.next_id - 1

    def cancel(self, source):
        self.timers.pop(source, None)

    def run_frame(self):
        for source, (_delay, fn) in list(self.timers.items()):
            del self.timers[source]
            fn()


def test_pointer_motion_reaches_the_window_once_per_frame_with_the_newest_time():
    from hover_coalescer import HoverCoalescer

    frames, delivered = FakeFrames(), []
    hover = HoverCoalescer(delivered.append, schedule=frames.schedule, cancel=frames.cancel)
    for value in (1.0, 2.0, 3.0, 4.0):      # four motion events within one frame
        hover.push(value)
    assert delivered == [] and len(frames.timers) == 1   # one timer, not four
    frames.run_frame()
    assert delivered == [4.0] and not hover.pending
    hover.push(9.0)
    frames.run_frame()
    assert delivered == [4.0, 9.0]
    assert all(delay == 16 for delay, _fn in [(16, None)])  # one 60 Hz frame


def test_release_or_leave_drops_a_pending_motion_so_it_cannot_land_afterwards():
    from hover_coalescer import HoverCoalescer

    frames, delivered = FakeFrames(), []
    hover = HoverCoalescer(delivered.append, schedule=frames.schedule, cancel=frames.cancel)
    hover.push(5.0)
    hover.drop()                      # drag released / pointer left the bar
    frames.run_frame()
    assert delivered == [] and frames.timers == {} and not hover.pending
    hover.drop()                      # idempotent
    hover.push(6.0)                   # and usable again afterwards
    frames.run_frame()
    assert delivered == [6.0]
