"""Bounded HLS fetching against SmoothCast's real loopback HTTP handler."""
from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pychromecast
import pytest

import castctl
import server as hls_server
from fakecast import FakeCastReceiver
from fakecast.media import FetchResult, HlsFetcher, MediaFetchError
from pychromecast_backend import PyChromecastBackend


@pytest.fixture
def media_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(hls_server, "ROOT", tmp_path)
    token = "0123456789abcdef0123456789abcdef"
    segment_name = f"segment-{token}-0.ts"
    (tmp_path / segment_name).write_bytes(b"0123456789abcdefghij")
    (tmp_path / f"movie-{token}.m3u8").write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:1\n"
        "#EXTINF:0.5,\n#EXT-X-BYTERANGE:10@0\n" + segment_name + "\n"
        "#EXTINF:0.75,\n#EXT-X-BYTERANGE:5@10\n" + segment_name + "\n"
        "#EXT-X-ENDLIST\n",
        "utf-8",
    )
    hls_server.write_policy(
        tmp_path, hls_server.make_policy("127.0.0.1", token=token),
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), hls_server.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_port}/movie-{token}.m3u8"
    try:
        yield url
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=1)


def wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_fetches_playlist_and_byte_range_segments_with_cast_mime_and_no_cors(media_endpoint):
    fetcher = HlsFetcher(segment_delay=0.01)
    started = time.monotonic()
    result = fetcher.fetch(media_endpoint)
    elapsed = time.monotonic() - started

    assert result.ended
    assert result.duration == pytest.approx(1.25)
    assert result.segment_count == 2
    assert result.bytes_received == result.requests[0]["bytes"] + 15
    assert [request["status"] for request in result.requests] == [200, 206, 206]
    assert result.requests[0]["content_type"] == "application/vnd.apple.mpegurl"
    assert [request["content_type"] for request in result.requests[1:]] == [
        "video/mp2t", "video/mp2t",
    ]
    assert result.requests[1]["content_range"] == "bytes 0-9/20"
    assert result.requests[2]["content_range"] == "bytes 10-14/20"
    assert result.cors_origins == (None, None, None)
    assert elapsed >= 0.02


def test_fetch_network_error_preserves_reason_type_without_raw_message(monkeypatch):
    from urllib.error import URLError

    fetcher = HlsFetcher()

    def refused(*_args, **_kwargs):
        raise URLError(ConnectionRefusedError(111, "private diagnostic text"))

    monkeypatch.setattr(fetcher._opener, "open", refused)
    with pytest.raises(MediaFetchError) as raised:
        fetcher._get("http://127.0.0.1:12345/test.m3u8")
    assert str(raised.value) == "HTTP fetch failed (network: URLError/ConnectionRefusedError errno=111)"


def test_failed_segment_context_distinguishes_live_server_loss_from_initial_bind(media_endpoint, monkeypatch):
    from urllib.error import URLError

    fetcher = HlsFetcher()
    real_open = fetcher._opener.open

    def refuse_segment(request, **kwargs):
        if request.full_url.endswith(".ts"):
            raise URLError(ConnectionRefusedError(111, "private diagnostic text"))
        return real_open(request, **kwargs)

    monkeypatch.setattr(fetcher._opener, "open", refuse_segment)
    with pytest.raises(MediaFetchError, match="ConnectionRefusedError"):
        fetcher.fetch(media_endpoint)
    context = fetcher.failure_context()
    assert "phase=media segment" in context
    assert "successful_requests=1" in context
    assert "completed_segments=0" in context
    assert fetcher.bytes_received > 0
    assert media_endpoint not in context and "private diagnostic text" not in context


def test_initial_playlist_refusal_context_is_distinct(monkeypatch):
    from urllib.error import URLError

    fetcher = HlsFetcher()
    def refuse(*args, **kwargs):
        raise URLError(ConnectionRefusedError(111, "private diagnostic text"))

    monkeypatch.setattr(fetcher._opener, "open", refuse)
    with pytest.raises(MediaFetchError, match="ConnectionRefusedError"):
        fetcher.fetch("http://127.0.0.1:12345/test.m3u8")
    assert fetcher.failure_context() == (
        "phase=playlist; successful_requests=0; bytes=0; completed_segments=0")


def test_transient_network_error_retries_once_then_succeeds(media_endpoint, monkeypatch):
    from urllib.error import URLError

    fetcher = HlsFetcher()
    real_open = fetcher._opener.open
    calls: list[tuple] = []

    def flaky(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise URLError(ConnectionResetError(104, "transient reset"))
        return real_open(*args, **kwargs)

    monkeypatch.setattr(fetcher._opener, "open", flaky)
    body, content_type, _cors = fetcher._get(media_endpoint)
    assert content_type == "application/vnd.apple.mpegurl"
    assert body  # the retried request returned the real playlist
    assert len(calls) == 2  # one transient abort plus exactly one retry


def test_persistent_network_error_surfaces_after_one_retry(monkeypatch):
    from urllib.error import URLError

    fetcher = HlsFetcher()
    calls: list[int] = []

    def refused(*_args, **_kwargs):
        calls.append(1)
        raise URLError(ConnectionRefusedError(111, "private diagnostic text"))

    monkeypatch.setattr(fetcher._opener, "open", refused)
    with pytest.raises(MediaFetchError) as raised:
        fetcher._get("http://127.0.0.1:12345/test.m3u8")
    assert len(calls) == 2  # one bounded retry, then an honest failure
    assert str(raised.value) == "HTTP fetch failed (network: URLError/ConnectionRefusedError errno=111)"


def test_http_status_error_is_never_retried(monkeypatch):
    from urllib.error import HTTPError

    fetcher = HlsFetcher()
    calls: list[int] = []

    def not_found(*_args, **_kwargs):
        calls.append(1)
        raise HTTPError("http://127.0.0.1:12345/test.m3u8", 404, "Not Found", {}, None)

    monkeypatch.setattr(fetcher._opener, "open", not_found)
    with pytest.raises(MediaFetchError, match="404"):
        fetcher._get("http://127.0.0.1:12345/test.m3u8")
    assert len(calls) == 1  # a responder status is a result, not a transient abort


def test_rejects_non_loopback_segment_before_network_access(media_endpoint):
    playlist_url = media_endpoint
    body, _content_type, _cors = HlsFetcher()._get(playlist_url)
    text = body.decode().replace(
        "segment-0123456789abcdef0123456789abcdef-0.ts",
        "http://example.com/segment.ts",
    )
    # Exercise the same private parser without making any request to example.com.
    class PlaylistOnlyFetcher(HlsFetcher):
        def _get(self, url, **kwargs):
            if url == playlist_url:
                return text.encode(), "application/vnd.apple.mpegurl", None
            return super()._get(url, **kwargs)

    with pytest.raises(MediaFetchError, match="loopback"):
        PlaylistOnlyFetcher().fetch(playlist_url)


def test_cast_backend_load_fetches_hls_and_emits_buffering_progress_and_finished(
    media_endpoint,
):
    with FakeCastReceiver() as receiver:
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), "test-model", "Loopback Receiver"),
            tries=1,
            retry_wait=0.1,
            timeout=1,
        )
        browser = SimpleNamespace(stop_discovery=lambda: None)

        def discover(*, callback, **_kwargs):
            callback(cast)
            return browser

        backend = PyChromecastBackend(discover=discover)
        updates: list[dict[str, object]] = []
        receiver.slow_segments(0.1)
        try:
            assert backend.scan(timeout=0)[0].name == "Loopback Receiver"
            cast.wait(timeout=2)
            cast.start_app("CC1AD845")
            assert wait_for(lambda: any(
                namespace.endswith(".receiver") and data.get("type") == "LAUNCH"
                for namespace, data in receiver.calls
            ))
            unsubscribe = backend.subscribe("Loopback Receiver", updates.append)
            assert backend.command("Loopback Receiver", "cast", media_endpoint)[0]
            assert wait_for(lambda: bool(receiver.media_fetch_results))
            assert receiver.media_fetch_results[0].ended
            assert receiver.media_fetch_results[0].segment_count == 2
            assert wait_for(lambda: any(
                status.get("player_state") == "IDLE"
                and status.get("idle_reason") == "FINISHED"
                for status in updates
            ))
            assert any(
                status.get("player_state") == "BUFFERING" for status in updates
            )
            assert any(
                status.get("player_state") == "PLAYING" for status in updates
            )
            assert max(float(status.get("current_time", 0)) for status in updates) >= 1.25
            unsubscribe()
        finally:
            backend.close()


@pytest.mark.multicast
@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") != "true"
    or os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1"
    or os.environ.get("SMOOTHCAST_RUN_CATT_CONTRACT") != "1",
    reason="catt discovery contract runs only in its isolated Linux CI job",
)
def test_catt_backend_contract_uses_only_the_loopback_fake(media_endpoint):
    # catt selects by friendly name; a fake advertised by another test worker with
    # the default name would otherwise answer in this receiver's place.
    receiver = FakeCastReceiver(port=8009, profile="chromecast-gen2", advertise=True,
                                name=f"SmoothCast Contract {uuid.uuid4().hex[:8]}")
    receiver.slow_segments(1)
    try:
        receiver.start()
    except OSError as exc:
        pytest.skip(f"loopback Cast port 8009 is unavailable: {exc}")

    backend = castctl.CattBackend()
    try:
        if not receiver.advertisement_active:
            pytest.skip(f"loopback mDNS unavailable: {receiver.advertising_error}")
        try:
            devices = backend.scan(timeout=15)
        except subprocess.TimeoutExpired:
            pytest.skip("catt scan timed out because loopback multicast is unavailable")
        fake = [
            device for device in devices
            if device.host == "127.0.0.1" and device.port == receiver.port
        ]
        if not fake:
            pytest.skip("catt could not discover the loopback fake over mDNS")
        target = fake[0].name
        assert backend.info(target, timeout=8) is not None
        assert receiver.calls, "catt info was answered by another receiver"
        cast_ok, cast_why = backend.command(target, "cast", media_endpoint, timeout=15)
        assert cast_ok, f"catt cast refused: {cast_why!r}; fake saw {[d.get('type') for _n, d in receiver.calls]}"
        assert wait_for(
            lambda: any(data.get("type") == "LOAD" for _ns, data in receiver.calls),
            timeout=5,
        )
        ok, why = backend.command(target, "pause", timeout=8)
        assert ok, f"catt pause refused: {why!r}"
        assert wait_for(lambda: bool(receiver.media_fetch_results), timeout=10)
        ok, why = backend.command(target, "stop", timeout=8)
        assert ok, f"catt stop refused: {why!r}"
        sent = [data.get("type") for _namespace, data in receiver.calls]
        assert "LOAD" in sent
        assert "PAUSE" in sent
        assert "STOP" in sent
    finally:
        backend.close()
        receiver.stop()



def test_cancel_during_real_playlist_read_never_publishes_fetch_evidence(media_endpoint, monkeypatch):
    cancelled = threading.Event()
    fetcher = HlsFetcher(cancelled=cancelled)
    real_open = fetcher._opener.open

    def open_then_cancel(*args, **kwargs):
        response = real_open(*args, **kwargs)
        cancelled.set()
        return response

    monkeypatch.setattr(fetcher._opener, "open", open_then_cancel)
    with pytest.raises(MediaFetchError, match="HLS fetch was cancelled"):
        fetcher.fetch(media_endpoint)
    assert fetcher.requests == [] and fetcher.bytes_received == 0
    assert fetcher.segment_count == 0 and fetcher.duration == 0.0


@pytest.mark.parametrize("ended", [False, True])
def test_fetch_progress_and_completion_never_undo_an_acknowledged_pause(monkeypatch, ended):
    receiver = FakeCastReceiver()
    sent = []
    monkeypatch.setattr(receiver, "_send", lambda _client, _request, _ns, data: sent.append(data))

    def command(kind, **data):
        receiver._media_command(None, None, {"type": kind, **data})
        return sent[-1]["status"][0]

    def fetch(_self, _url, on_segment):
        on_segment(0.5, 1)
        return FetchResult(1.25, 2, 15, ended, (), ())

    monkeypatch.setattr(HlsFetcher, "fetch", fetch)
    command("LOAD", media={"contentId": "http://127.0.0.1/movie.mp4"})
    command("SEEK", currentTime=0.25)
    command("PAUSE")
    sent.clear()

    receiver._fetch_media(None, None, "unused", receiver._fetch_cancelled)

    statuses = [event["status"][0] for event in sent]
    assert [(s["playerState"], s["currentTime"]) for s in statuses] == [("PAUSED", 0.25)] * 2
    resumed = command("PLAY")
    assert (resumed["playerState"], resumed.get("idleReason")) == (
        ("IDLE", "FINISHED") if ended else ("PLAYING", None))


@pytest.mark.parametrize("follow, played", [(True, [0.5, 1.25, 1.75]), (False, [0.5, 1.25])])
def test_a_live_playlist_is_followed_only_when_asked(media_endpoint, tmp_path, monkeypatch, follow, played):
    playlist, = tmp_path.glob("movie-*.m3u8")
    whole = playlist.read_text("utf-8")
    segment = next(line for line in whole.splitlines() if line.endswith(".ts"))
    playlist.write_text(whole.replace("#EXT-X-ENDLIST\n", ""), "utf-8")
    grown = whole.replace("#EXT-X-ENDLIST", f"#EXTINF:0.5,\n#EXT-X-BYTERANGE:5@15\n{segment}\n#EXT-X-ENDLIST")
    fetcher = HlsFetcher(follow=follow)
    monkeypatch.setattr(fetcher, "_pause", lambda _seconds: playlist.write_text(grown, "utf-8"))
    positions = []
    result = fetcher.fetch(media_endpoint, lambda position, _count: positions.append(position))
    assert positions == pytest.approx(played)       # nothing is played twice
    assert result.ended is follow
