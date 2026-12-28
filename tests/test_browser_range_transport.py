"""Owner isolation and deadline fencing for browser media byte requests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from browser_range_transport import MAX_SOURCES, RangeRegistry
from growing_file import Cancelled, Stalled

OWNER = "a" * 64
OTHER = "b" * 64


def request_for(session):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        request = session.poll(OWNER)
        if request is not None:
            return request
        time.sleep(0.001)
    raise AssertionError("decoder did not request bytes")


def test_exact_owner_bound_range_reply_and_duplicate_rejection():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    assert registry.get(OTHER, session.id) is None
    assert registry.get(OWNER, session.id) is session
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.fetch, 4, 4, 3)
        try:
            request = request_for(session)
            assert (request["offset"], request["length"]) == (4, 4)
            with pytest.raises(PermissionError):
                session.poll(OTHER)
            with pytest.raises(PermissionError):
                session.reply(OTHER, request["id"], b"abcd")
            assert not session.reply(OWNER, "wrong-id", b"abcd")
            assert not session.reply(OWNER, request["id"], b"a")
            assert session.reply(OWNER, request["id"], b"abcd")
            assert not session.reply(OWNER, request["id"], b"abcd")
            assert pending.result(timeout=2) == b"abcd"
        finally:
            registry.close()


def test_timeout_and_new_request_fence_late_reply():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            pending = pool.submit(session.fetch, 0, 4, 0.5)
            old = request_for(session)
            with pytest.raises(Stalled):
                pending.result(timeout=2)
            pending = pool.submit(session.fetch, 0, 4, 3)
            new = request_for(session)
            assert new["id"] != old["id"]
            assert not session.reply(OWNER, old["id"], b"old!")
            assert session.reply(OWNER, new["id"], b"new!")
            assert pending.result(timeout=2) == b"new!"
        finally:
            registry.close()


def test_revoke_owner_wakes_decoder_and_discards_source():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    other = registry.create(OTHER, 8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.source.read, 0, 2)
        try:
            request = request_for(session)
            registry.retain_owner_keys(lambda key: key == OTHER)
            with pytest.raises(Cancelled):
                pending.result(timeout=2)
            assert not session.reply(OWNER, request["id"], b"abcdefgh")
            assert registry.get(OWNER, session.id) is None
            assert registry.get(OTHER, other.id) is other
        finally:
            registry.close()


def test_registry_capacity_and_close_are_bounded():
    registry = RangeRegistry()
    with pytest.raises(ValueError):
        registry.create("invalid", 8)
    sessions = [registry.create(OWNER, 8) for _ in range(MAX_SOURCES)]
    with pytest.raises(Stalled):
        registry.create(OWNER, 8)
    registry.remove(sessions[0].id)
    registry.create(OWNER, 8)
    registry.close()
    with pytest.raises(Stalled):
        registry.create(OWNER, 8)


def test_loopback_decoder_url_reads_only_requested_blocks_and_expires():
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    from browser_range_source import BLOCK_BYTES

    registry = RangeRegistry()
    total = 64 * 1024 * 1024
    session = registry.create(OWNER, total)
    url = session.input_url()
    assert session.input_url() == url
    target = urlsplit(url)
    assert target.hostname == "127.0.0.1"

    def read_tail():
        conn = HTTPConnection(target.hostname, target.port, timeout=3)
        try:
            conn.request("GET", target.path, headers={"Range": f"bytes={total - 4}-"})
            with conn.getresponse() as response:
                return response.status, response.read()
        finally:
            conn.close()

    def read_open_range():
        conn = HTTPConnection(target.hostname, target.port, timeout=3)
        try:
            conn.request("GET", target.path, headers={"Range": "bytes=0-"})
            with conn.getresponse() as response:
                return response.status, response.getheader("Content-Range"), response.read()
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            pending = pool.submit(read_tail)
            request = request_for(session)
            assert request["offset"] + request["length"] == total
            assert request["length"] < total // 100
            block = bytes(request["length"] - 4) + b"tail"
            assert session.reply(OWNER, request["id"], block)
            assert pending.result(timeout=2) == (206, b"tail")

            pending = pool.submit(read_open_range)
            request = request_for(session)
            assert (request["offset"], request["length"]) == (0, BLOCK_BYTES)
            assert session.reply(OWNER, request["id"], b"x" * BLOCK_BYTES)
            status, content_range, body = pending.result(timeout=2)
            assert status == 206
            assert content_range == f"bytes 0-{BLOCK_BYTES - 1}/{total}"
            assert len(body) == BLOCK_BYTES
        finally:
            registry.remove(session.id)
    assert read_tail()[0] == 404
    with pytest.raises(Cancelled):
        session.input_url()


def test_ffprobe_reads_faststart_mp4_without_transferring_full_source(tmp_path, monkeypatch):
    import shutil
    import streamer
    import struct
    import subprocess

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg and ffprobe are required")
    media = tmp_path / "faststart.mp4"
    subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=size=64x64:rate=10",
         "-t", "1", "-c:v", "mpeg4", "-movflags", "+faststart", str(media)],
        check=True, capture_output=True, timeout=10,
    )
    prefix = media.read_bytes()
    padding = 16 * 1024 * 1024
    with media.open("ab") as output:
        output.write(struct.pack(">I4s", padding, b"free"))
        output.truncate(len(prefix) + padding)

    monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda _name: ffprobe)
    registry = RangeRegistry()
    session = registry.create(OWNER, media.stat().st_size)
    with ThreadPoolExecutor(max_workers=1) as pool, media.open("rb") as source:
        try:
            probe = pool.submit(streamer.ffprobe_browser, session, "faststart.mp4")
            sent = 0
            while not probe.done():
                request = session.poll(OWNER)
                if request is None:
                    time.sleep(0.005)
                    continue
                source.seek(request["offset"])
                data = source.read(request["length"])
                assert session.reply(OWNER, request["id"], data)
                sent += len(data)
            result = probe.result()
            assert (result.vcodec, result.width, result.size) == ("mpeg4", 64, session.total)
            assert result.path == Path("faststart.mp4")
            assert result.browser_source is session
            assert not result.direct_ok
            assert 0 < sent < session.total // 10

            # Exercise the actual input arguments shared by the HLS encoder.
            encode = pool.submit(
                subprocess.run,
                [ffmpeg, "-v", "error", *streamer._browser_encoder_input(result),
                 "-frames:v", "1", "-f", "null", "-"],
                check=True, capture_output=True, timeout=10,
            )
            while not encode.done():
                request = session.poll(OWNER)
                if request is None:
                    time.sleep(0.005)
                    continue
                source.seek(request["offset"])
                data = source.read(request["length"])
                assert session.reply(OWNER, request["id"], data)
                sent += len(data)
            encode.result()
            assert sent < session.total // 10
        finally:
            registry.close()


def test_ffprobe_finds_tail_index_mp4_without_transferring_full_source(tmp_path, monkeypatch):
    import shutil
    import streamer
    import struct
    import subprocess

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg and ffprobe are required")
    media = tmp_path / "tail-index.mp4"
    # No +faststart: the moov index is written after the media data.
    subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=size=64x64:rate=10",
         "-t", "1", "-c:v", "mpeg4", str(media)],
        check=True, capture_output=True, timeout=10,
    )
    assert media.read_bytes().find(b"moov") > media.read_bytes().find(b"mdat")
    prefix_size = media.stat().st_size
    padding = 16 * 1024 * 1024
    with media.open("ab") as output:
        output.write(struct.pack(">I4s", padding, b"free"))
        output.truncate(prefix_size + padding)

    monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda _name: ffprobe)
    registry = RangeRegistry()
    session = registry.create(OWNER, media.stat().st_size)
    with ThreadPoolExecutor(max_workers=1) as pool, media.open("rb") as source:
        try:
            probe = pool.submit(streamer.ffprobe_browser, session, "tail-index.mp4")
            sent = 0
            while not probe.done():
                request = session.poll(OWNER)
                if request is None:
                    time.sleep(0.005)
                    continue
                source.seek(request["offset"])
                data = source.read(request["length"])
                assert session.reply(OWNER, request["id"], data)
                sent += len(data)
            result = probe.result()
            assert (result.vcodec, result.width, result.size) == ("mpeg4", 64, session.total)
            assert 0 < sent < session.total // 10
        finally:
            registry.close()


def test_seek_near_end_reads_only_index_and_nearby_bytes(tmp_path, monkeypatch):
    import shutil
    import streamer
    import struct
    import subprocess

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg and ffprobe are required")
    media = tmp_path / "seek.mp4"
    subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10",
         "-t", "20", "-c:v", "mpeg4", "-g", "10", "-movflags", "+faststart", str(media)],
        check=True, capture_output=True, timeout=20,
    )
    prefix_size = media.stat().st_size
    padding = 16 * 1024 * 1024
    with media.open("ab") as output:
        output.write(struct.pack(">I4s", padding, b"free"))
        output.truncate(prefix_size + padding)

    monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda _name: ffprobe)
    registry = RangeRegistry()
    session = registry.create(OWNER, media.stat().st_size)
    with ThreadPoolExecutor(max_workers=1) as pool, media.open("rb") as source:
        try:
            def pump(job):
                sent = 0
                while not job.done():
                    request = session.poll(OWNER)
                    if request is None:
                        time.sleep(0.005)
                        continue
                    source.seek(request["offset"])
                    data = source.read(request["length"])
                    assert session.reply(OWNER, request["id"], data)
                    sent += len(data)
                job.result()
                return sent

            result_job = pool.submit(streamer.ffprobe_browser, session, "seek.mp4")
            sent = pump(result_job)
            result = result_job.result()
            encode = pool.submit(
                subprocess.run,
                [ffmpeg, "-v", "error", *streamer._browser_encoder_input(result)[:-2],
                 "-ss", "19", *streamer._browser_encoder_input(result)[-2:],
                 "-frames:v", "1", "-f", "null", "-"],
                check=True, capture_output=True, timeout=10,
            )
            sent += pump(encode)
            # Index plus the final seconds only: never the 16 MiB trailing body.
            assert 0 < sent < session.total // 10
        finally:
            registry.close()


def test_browser_probe_rejects_unregistered_url_and_unsupported_container():
    import streamer

    registry = RangeRegistry()
    try:
        session = registry.create(OWNER, 8)
        with pytest.raises(TypeError):
            streamer.ffprobe_browser("http://127.0.0.1:1234/private", "film.mp4")
        with pytest.raises(ValueError):
            streamer.ffprobe_browser(session, "../film.mp4")
        with pytest.raises(streamer.StreamPreparationError):
            streamer.ffprobe_browser(session, "film.mkv")
    finally:
        registry.close()


def test_browser_media_rejects_direct_and_complete_file_features_before_start():
    import streamer

    registry = RangeRegistry()
    try:
        source = registry.create(OWNER, 8)
        media = streamer.MediaInfo(path=Path("movie.mp4"), browser_source=source)
        # No encoder, server, or receiver is constructed for these refusals.
        session = streamer.Session.__new__(streamer.Session)
        with pytest.raises(streamer.StreamPreparationError, match="HLS relay"):
            session.start_direct(media, device="TV", subs_file=None,
                                 subs_disabled=True, title="movie")
        with pytest.raises(streamer.StreamPreparationError, match="completed upload"):
            session.start_transcode(media, 0, device="TV", quality="balanced",
                                    audio_profile="original", subs_file=Path("movie.srt"),
                                    burn_subs=True, title="movie")
        assert streamer._browser_encoder_input(media)[-1] == source.input_url()
        registry.remove(source.id)
        with pytest.raises(Cancelled):
            streamer._browser_encoder_input(media)
    finally:
        registry.close()


def test_non_ascii_or_non_string_owner_is_a_plain_mismatch_not_a_crash():
    registry = RangeRegistry()
    session = registry.create(OWNER, 8)
    try:
        for bad in ("\u00e9" * 64, "\ud800" * 64, "", None, b"a" * 64, 7):
            assert not session.owns(bad)
            assert registry.get(bad, session.id) is None
            with pytest.raises(PermissionError):
                session.poll(bad)
            with pytest.raises(PermissionError):
                session.reply(bad, "x", b"")
        assert registry.get(OWNER, session.id) is session
    finally:
        registry.close()


def test_retain_owner_keys_predicate_error_still_retires_sessions_and_may_reenter():
    registry = RangeRegistry()
    first = registry.create(OWNER, 8)
    second = registry.create(OTHER, 8)

    def explode(key):
        registry.get(key, first.id)  # re-entering must not deadlock
        raise RuntimeError("boom")

    try:
        with pytest.raises(RuntimeError):
            registry.retain_owner_keys(explode)
        assert registry.get(OWNER, first.id) is None
        assert registry.get(OTHER, second.id) is None
        with pytest.raises(Cancelled):
            first.input_url()
        with pytest.raises(Cancelled):
            second.source.read(0, 1)
    finally:
        registry.close()
