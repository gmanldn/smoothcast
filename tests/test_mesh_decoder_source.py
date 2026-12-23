"""Verified mesh decoder relay contracts (#7971); no real receiver."""
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

import growing_http
from growing_file import Cancelled
from mesh_playback_source import MeshPlaybackSource
import streamer

RECONNECT = ["-reconnect", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "2"]


def source():
    files = SimpleNamespace(peer_url=lambda origin: "http://127.0.0.1:666/")
    return MeshPlaybackSource(files, "qh:" + "a" * 32, "peer",
                              "http://127.0.0.1:666/", 1024, "generation")


def test_mesh_relay_is_stable_and_revoked_exactly_once(monkeypatch):
    published, revoked = [], []
    url = "http://127.0.0.1:12345/token"
    monkeypatch.setattr(growing_http, "publish", lambda s: published.append(s) or url)
    monkeypatch.setattr(growing_http, "unpublish", revoked.append)
    item = source()
    assert item.http_range_window == 256 * 1024
    assert item.input_url() == item.input_url() == url
    assert published == [item]
    item.close()
    item.cancel()
    assert revoked == [url]
    with pytest.raises(Cancelled):
        item.input_url()


def test_mesh_probe_and_encoder_use_the_same_restricted_generation(monkeypatch):
    item = source()
    url = "http://127.0.0.1:12345/token"
    monkeypatch.setattr(growing_http, "publish", lambda s: url)
    monkeypatch.setattr(growing_http, "unpublish", lambda u: None)
    calls = []

    def probe(media, input_name, *, cancel, browser, suffix=".mp4"):
        calls.append((input_name, browser, cancel))
        return media

    monkeypatch.setattr(streamer, "_probe_media", probe)
    try:
        media = streamer.ffprobe_mesh(item, "film.mp4")
        assert media.path == Path("film.mp4") and media.size == item.total
        assert media.browser_source is item
        assert calls == [(url, True, None)]
        assert streamer._browser_encoder_input(media) == [
            "-protocol_whitelist", "http,tcp", *RECONNECT, "-f", "mov",
            "-enable_drefs", "0", "-use_absolute_path", "0", "-i", url]
        assert not streamer._direct_capable(media)[0]
    finally:
        item.close()


@pytest.mark.parametrize("name", ["film.avi", "../film.mp4", "https://x/film.mp4"])
def test_mesh_rejects_unsupported_input_before_publishing(monkeypatch, name):
    monkeypatch.setattr(growing_http, "publish", lambda s: pytest.fail("published"))
    item = source()
    with pytest.raises((ValueError, streamer.StreamPreparationError)):
        streamer.ffprobe_mesh(item, name)
    with pytest.raises(Cancelled):
        item.input_url()


def test_mesh_rejects_arbitrary_url_and_pre_cancelled_probe(monkeypatch):
    monkeypatch.setattr(growing_http, "publish", lambda s: pytest.fail("published"))
    with pytest.raises(TypeError):
        streamer.ffprobe_mesh("http://127.0.0.1:12345/token", "film.mp4")
    item = source()
    event = threading.Event()
    event.set()
    with pytest.raises(streamer.StreamError):
        streamer.ffprobe_mesh(item, "film.mp4", cancel=event)
    with pytest.raises(Cancelled):
        item.input_url()


def test_failed_probe_revokes_the_relay(monkeypatch):
    item = source()
    revoked = []
    url = "http://127.0.0.1:12345/token"
    monkeypatch.setattr(growing_http, "publish", lambda s: url)
    monkeypatch.setattr(growing_http, "unpublish", revoked.append)

    def fail(*args, **kwargs):
        raise streamer.StreamError("fixture")

    monkeypatch.setattr(streamer, "_probe_media", fail)
    with pytest.raises(streamer.StreamError):
        streamer.ffprobe_mesh(item, "film.mp4")
    assert revoked == [url]
    with pytest.raises(Cancelled):
        item.input_url()


def test_real_probe_and_first_decode_read_only_a_fraction_of_mesh_file(tmp_path, monkeypatch):
    import shutil
    import struct
    import subprocess

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg and ffprobe required")
    path = tmp_path / "film.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                    "color=size=64x64:rate=10", "-t", "1", "-c:v", "mpeg4",
                    "-movflags", "+faststart", str(path)],
                   check=True, capture_output=True, timeout=10)
    prefix = path.stat().st_size
    padding = 16 * 1024 * 1024
    with path.open("ab") as out:
        out.write(struct.pack(">I4s", padding, b"free"))
        out.truncate(prefix + padding)
    total = path.stat().st_size
    sent = []
    url = "http://127.0.0.1:666/"

    class Reply:
        status = 206

        def __init__(self, first, last):
            self.first, self.last = first, last

        def getheader(self, key):
            return {"Content-Range": f"bytes {self.first}-{self.last}/{total}",
                    "Content-Length": str(self.last - self.first + 1),
                    "X-SmoothCast-Generation": "generation"}.get(key)

        def read(self, length):
            with path.open("rb") as inp:
                inp.seek(self.first)
                data = inp.read(length)
            sent.append(len(data))
            return data

    def open_range(peer_url, key, header, head, *, timeout):
        assert peer_url == url and not head
        first, last = map(int, header.removeprefix("bytes=").split("-"))
        return SimpleNamespace(close=lambda: None), Reply(first, last)

    files = SimpleNamespace(peer_url=lambda origin: url, _open=open_range)
    item = MeshPlaybackSource(files, "qh:" + "a" * 32, "peer", url, total, "generation")
    monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda name: ffprobe)
    try:
        info = streamer.ffprobe_mesh(item, "film.mp4")
        assert (info.vcodec, info.width, info.size) == ("mpeg4", 64, total)
        subprocess.run([ffmpeg, "-v", "error", *streamer._browser_encoder_input(info),
                        "-frames:v", "1", "-f", "null", "-"],
                       check=True, capture_output=True, timeout=10)
        assert 0 < sum(sent) < total // 10
    finally:
        item.close()


def test_mesh_matroska_probe_and_encoder_use_the_matroska_demuxer(monkeypatch):
    item = source()
    url = "http://127.0.0.1:12345/token"
    monkeypatch.setattr(growing_http, "publish", lambda s: url)
    monkeypatch.setattr(growing_http, "unpublish", lambda u: None)
    seen = []

    def probe(media, input_name, *, cancel, browser, suffix=".mp4"):
        seen.append(suffix)
        return media

    monkeypatch.setattr(streamer, "_probe_media", probe)
    try:
        media = streamer.ffprobe_mesh(item, "film.mkv")
        assert seen == [".mkv"]
        assert streamer._browser_encoder_input(media) == [
            "-protocol_whitelist", "http,tcp", *RECONNECT, "-f", "matroska,webm", "-i", url]
    finally:
        item.close()


def _mp4(tmp_path, seconds, bitrate):
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required")
    path = tmp_path / "film.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=640x480:rate=25", "-t", str(seconds), "-c:v", "mpeg4",
                    "-b:v", bitrate, "-minrate", bitrate, "-maxrate", bitrate, "-movflags", "+faststart", str(path)],
                   check=True, capture_output=True, timeout=30)
    return ffmpeg, path


class _Swarm:
    """Two peers over one file; peer "a" can be made to die after N block reads."""

    def __init__(self, path, die_after):
        self.path, self.die_after = path, die_after
        self.urls = {"a": "http://10.0.0.1:666/", "b": "http://10.0.0.2:666/"}
        self.served = {"a": 0, "b": 0}
        self.total = path.stat().st_size

    def peer_url(self, origin):
        if origin == "a" and self.served["a"] >= self.die_after:
            return None
        return self.urls.get(origin)

    def peers_with(self, key):
        return ["a", "b"]

    def _open(self, url, key, header, head, *, timeout):
        name = "a" if url == self.urls["a"] else "b"
        first, last = map(int, header.removeprefix("bytes=").split("-"))
        swarm = self
        if not head:
            self.served[name] += 1

        class Reply:
            status = 206

            def getheader(self, k):
                return {"Content-Range": f"bytes {first}-{last}/{swarm.total}",
                        "Content-Length": str(last - first + 1),
                        "X-SmoothCast-Generation": f"gen-{name}"}.get(k)

            def read(self, length):
                with swarm.path.open("rb") as inp:
                    inp.seek(first)
                    return inp.read(length)

        return SimpleNamespace(close=lambda: None), Reply()


def test_real_decode_continues_on_a_second_peer_when_the_origin_dies(tmp_path, monkeypatch):
    import subprocess
    from mesh_playback_source import open_source

    ffmpeg, path = _mp4(tmp_path, 6, "8M")
    assert path.stat().st_size > 6 * 256 * 1024
    swarm = _Swarm(path, die_after=3)
    item = open_source(swarm, "qh:" + "a" * 32)
    assert item is not None
    try:
        out = subprocess.run(
            [ffmpeg, "-v", "error", *streamer._browser_encoder_input(
                SimpleNamespace(browser_source=item, path=path)), "-f", "framecrc", "-"],
            capture_output=True, timeout=30)
        assert out.returncode == 0, out.stderr
        frames = [ln for ln in out.stdout.decode().splitlines() if ln and not ln.startswith("#")]
        assert len(frames) == 150  # every frame, not just the first relay window
        assert swarm.served["a"] >= 3 and swarm.served["b"] > 0
    finally:
        item.close()


@pytest.mark.parametrize("suffix,muxer,codec", [
    (".mkv", "matroska", "mpeg4"), (".mp4", "mp4", "mpeg4")])
def test_first_frame_costs_a_bounded_fraction_of_each_peer_container(
        tmp_path, monkeypatch, suffix, muxer, codec):
    """Performance qualification (#7954): bytes fetched before the first decoded frame."""
    import shutil
    import subprocess

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg and ffprobe required")
    path = tmp_path / f"film{suffix}"
    made = subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=25",
         "-t", "30", "-c:v", codec, "-b:v", "8M", "-minrate", "8M", "-maxrate", "8M", "-f", muxer, str(path)],
        capture_output=True, timeout=60)
    if made.returncode:
        pytest.skip(f"ffmpeg cannot build {suffix} here")
    total, sent, url = path.stat().st_size, [], "http://127.0.0.1:666/"
    assert total > 20 * 256 * 1024

    class Reply:
        status = 206

        def __init__(self, first, last):
            self.first, self.last = first, last

        def getheader(self, key):
            return {"Content-Range": f"bytes {self.first}-{self.last}/{total}",
                    "Content-Length": str(self.last - self.first + 1),
                    "X-SmoothCast-Generation": "generation"}.get(key)

        def read(self, length):
            with path.open("rb") as inp:
                inp.seek(self.first)
                data = inp.read(length)
            sent.append(len(data))
            return data

    def open_range(peer_url, key, header, head, *, timeout):
        first, last = map(int, header.removeprefix("bytes=").split("-"))
        return SimpleNamespace(close=lambda: None), Reply(first, last)

    files = SimpleNamespace(peer_url=lambda origin: url, _open=open_range)
    item = MeshPlaybackSource(files, "qh:" + "a" * 32, "peer", url, total, "generation")
    monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda name: ffprobe)
    try:
        info = streamer.ffprobe_mesh(item, f"film{suffix}")
        subprocess.run([ffmpeg, "-v", "error", *streamer._browser_encoder_input(info),
                        "-frames:v", "1", "-f", "null", "-"],
                       check=True, capture_output=True, timeout=20)
        # Probe plus first frame: a few windows (header, cues, first cluster), never the file.
        assert 0 < sum(sent) <= 8 * 256 * 1024 and sum(sent) < total // 4
    finally:
        item.close()
