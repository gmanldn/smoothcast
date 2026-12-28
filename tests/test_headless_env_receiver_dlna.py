"""``SMOOTHCAST_RECEIVER`` accepts a DLNA description URL as well as host:port Cast (#2007).

Fake renderer only, ``gi`` blocked: UNVERIFIED against a real TV.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("src", "tests", "scripts"):
    sys.path.insert(0, str(ROOT / sub))

import dlna_receiver_port  # noqa: E402
import sc_core_steps  # noqa: E402
from fake_receivers import FakeDlnaRenderer, allow_loopback  # noqa: E402
from headless_owner import HeadlessOwner, run_in_thread  # noqa: E402


def test_no_receiver_named_is_none():
    assert sc_core_steps.make_receiver("") is None


def test_host_port_is_still_cast(monkeypatch):
    monkeypatch.setitem(sys.modules, "gi", None)
    import cast_receiver_port
    port = sc_core_steps.make_receiver("127.0.0.1:8009")
    assert isinstance(port, cast_receiver_port.CastReceiverPort)


def test_garbage_spec_is_refused(monkeypatch):
    monkeypatch.setitem(sys.modules, "gi", None)
    with pytest.raises(ValueError):
        sc_core_steps.make_receiver("not a receiver")


def test_dlna_description_url_plays_on_the_fake_renderer(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "gi", None)
    clip = tmp_path / "Film.mp4"
    clip.write_bytes(b"x" * 64)
    media = mock.Mock(path=clip, vcodec="h264", acodec="aac", pix_fmt="yuv420p",
                      width=1280, height=720, fps=25.0, duration=600.0)
    with allow_loopback(), FakeDlnaRenderer(name="Den TV") as tv, \
            mock.patch.object(dlna_receiver_port.streamer, "ffprobe", return_value=media), \
            mock.patch.object(dlna_receiver_port.streamer, "host_ip", return_value="127.0.0.1"):
        port = sc_core_steps.make_receiver(tv.location)
        assert isinstance(port, dlna_receiver_port.DlnaReceiverPort)
        owner = HeadlessOwner(spawn=run_in_thread)
        try:
            owner.attach(port)
            assert owner.handle("play", {"media": str(clip)})["accepted"]
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not tv.calls_of("SetAVTransportURI"):
                time.sleep(0.05)
            assert tv.calls_of("SetAVTransportURI")
        finally:
            owner.detach()
            port.close()
