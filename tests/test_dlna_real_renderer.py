"""SmoothCast's DLNA client against gmediarender, a renderer we did not write (#9204).

Run it through ``scripts/ci/run_gmediarender.sh``, which starts the renderer in a
private network namespace. It never starts or looks for a renderer itself.
"""
from __future__ import annotations

import ipaddress
import os
import time
from urllib.parse import urlsplit

import pytest

import dlna
import media_corpus as corpus

pytestmark = [pytest.mark.integration, pytest.mark.timeout(150)]

NO_RENDERER = "requires gmediarender: run through scripts/ci/run_gmediarender.sh"
FILE_A = "h264_high40_1080p30_aac.mp4"


@pytest.fixture(scope="module")
def renderer():
    url = os.environ.get("SMOOTHCAST_GMEDIARENDER_URL")
    if not url:
        if os.environ.get("SMOOTHCAST_GMEDIARENDER_REQUIRED"):
            pytest.fail(NO_RENDERER)
        pytest.skip(NO_RENDERER)
    host = urlsplit(url).hostname
    assert ipaddress.ip_address(host).is_loopback, url
    # Same seam as fake_receivers.allow_loopback: the client only talks to LAN
    # hosts, and this one address is where the renderer lives.
    real = dlna._private_host
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dlna, "_private_host", lambda other: other == host or real(other))
        yield dlna.parse_renderer(dlna._http_get(url, expected_host=host), url, host)


def _status(renderer) -> dict:
    status = dlna.info(renderer)
    assert status is not None, "GetTransportInfo failed"
    assert "current_time" in status, "GetPositionInfo failed"
    return status


def _wait(renderer, ready, what: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        status = _status(renderer)
        if ready(status):
            return status
        assert time.monotonic() < deadline, f"renderer never {what}: {status}"
        time.sleep(0.2)


def _positions_over(renderer, seconds: float) -> list[float]:
    """Every position read across *seconds*, the last one at or after the end."""
    end = time.monotonic() + seconds
    positions = []
    while True:
        last = time.monotonic() >= end
        positions.append(_status(renderer)["current_time"])
        if last:
            return positions
        time.sleep(0.2)


def test_play_pause_seek_stop(renderer, tmp_path):
    entry, = corpus.corpus_maker.generate(tmp_path, only={FILE_A})["files"]
    assert entry["generated"], entry
    server = dlna.ProgressiveFileServer(
        tmp_path / FILE_A, receiver_ip=renderer.host, bind_ip=renderer.host)
    try:
        dlna.set_uri(renderer, server.url(renderer.host), "SmoothCast corpus (a)")
        dlna.play(renderer)
        first = _wait(renderer, lambda s: s["player_state"] == "PLAYING"
                      and s["current_time"] >= 1, "started playing")["current_time"]
        second = _positions_over(renderer, 2)[-1]
        # RelTime is whole seconds.
        assert 1 <= second - first <= 3, (first, second)

        dlna.pause(renderer)
        held = _wait(renderer, lambda s: s["player_state"] == "PAUSED", "paused")["current_time"]
        assert set(_positions_over(renderer, 2)) == {held}

        dlna.seek(renderer, 5)
        # Paused, so the position stays where the seek put it.
        _wait(renderer, lambda s: abs(s["current_time"] - 5) <= 1, "reached the seek target")

        dlna.stop(renderer)
        _wait(renderer, lambda s: s["player_state"] == "IDLE", "stopped")
    finally:
        try:
            dlna.stop(renderer)
        finally:
            server.close()
