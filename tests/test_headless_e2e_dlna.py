"""Headless e2e: select a DLNA renderer and play on it through the real web portal (#2007, DLNA parity).

In-process (the daemon subprocess cannot reach loopback renderers: the DLNA client only
talks to RFC 1918 hosts, and that guard is not relaxed for tests). ``gi`` is blocked for the
module; the receiver is selected through ``receiver_ports.make_receiver_port`` from a
scanned Receivers panel (``POST /api/receivers`` list then select), as the daemon does.
Fake renderer only: UNVERIFIED against a real TV.
"""
from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("src", "tests", "scripts"):
    sys.path.insert(0, str(ROOT / sub))

import config_defaults  # noqa: E402
import dlna_receiver_port  # noqa: E402
import headless_e2e as e2e  # noqa: E402
import headless_portal  # noqa: E402
import receiver_ports  # noqa: E402
from fake_receivers import FakeDlnaRenderer, allow_loopback  # noqa: E402
from headless_owner import HeadlessOwner, run_in_thread  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture
def service(tmp_path, monkeypatch, isolated_headless_runtime):
    for name in ("config", "data", "cache", "state"):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(f"XDG_{name.upper()}_HOME", str(tmp_path / name))
    clip = tmp_path / "Film.mp4"
    clip.write_bytes(b"x" * 64)
    media = mock.Mock(path=clip, vcodec="h264", acodec="aac", pix_fmt="yuv420p",
                      width=1280, height=720, fps=25.0, duration=600.0)
    with allow_loopback(), FakeDlnaRenderer(name="Den TV") as tv, \
            mock.patch.object(dlna_receiver_port.streamer, "ffprobe", return_value=media), \
            mock.patch.object(dlna_receiver_port.streamer, "host_ip", return_value="127.0.0.1"):
        owner = HeadlessOwner(spawn=run_in_thread)
        monkeypatch.setitem(sys.modules, "gi", None)  # the headless core must never need GTK
        host = headless_portal.HeadlessPortalHost(
            owner, cfg=dict(config_defaults.DEFAULTS), save=lambda _cfg: None,
            scan_source=lambda: ([], [tv.renderer()]))
        owner.settings = lambda: host.cfg  # as the daemon wires it (sc_core_steps)
        host.receivers.refresh()
        assert until(lambda: host.receivers.rows() != []), isolated_headless_runtime.errors
        portal = headless_portal.HostedPortal(host, ("127.0.0.1", 0), e2e.PIN)
        client = e2e.PortalClient(portal.port)
        try:
            yield owner, tv, client, str(clip), portal.publish
        finally:
            port = getattr(owner, "_port", None)
            owner.detach()
            if port is not None:
                port.close()
            portal.close()


def until(condition, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return bool(condition())


def test_select_a_dlna_renderer_then_play_pause_seek_stop_through_the_portal(service):
    owner, tv, client, clip, publish = service
    client.login()
    # Before selection the portal refuses honestly, as for any receiver-less daemon.
    assert owner.handle("play", {"media": clip})["reason"] == "no_receiver_owner"

    renderer = tv.renderer()
    with pytest.raises(ImportError):
        importlib.import_module("gi")
    status, listed, _ = client.request("POST", "/api/receivers", {"op": "list"})
    row = next(r for r in listed["receivers"] if r["kind"] == "dlna")
    assert status == 200 and row["selectable"] and not row["selected"]
    status, chosen, _ = client.request("POST", "/api/receivers", {"op": "select", "id": row["id"]})
    assert status == 200 and chosen["selected"] == renderer.name
    assert owner.has_receiver
    assert owner.handle("queue.add", {"media": clip})["accepted"]
    publish()  # the daemon publishes after every local-API command
    queued = client.queue_ids()[0]

    client.play_queue_item(queued)
    assert until(lambda: tv.state == "PLAYING"), "the renderer never started"
    assert tv.uri.startswith("http://127.0.0.1:")
    state = client.state()
    assert state["active"] is True and state["receiver"] == renderer.name

    client.action("play_pause")
    assert until(lambda: tv.state == "PAUSED_PLAYBACK")
    client.action("play_pause")
    assert until(lambda: tv.state == "PLAYING")
    client.action("seek", value=90)
    assert until(lambda: tv.position == 90.0)
    assert owner.handle("volume", {"level": 0.25})["accepted"] and tv.volume == 25
    assert owner.receiver_view() == {
        "host": "127.0.0.1", "state": "PLAYING", "has_info": True, "active": True}

    client.action("stop")
    assert until(lambda: tv.state == "STOPPED")
    assert client.state()["active"] is False


def test_a_renderer_that_refuses_the_media_is_reported_not_silent(service):
    owner, tv, client, clip, publish = service
    client.login()
    renderer = tv.renderer()
    owner.attach(receiver_ports.make_receiver_port(renderer.key, dlna_by_key={renderer.key: renderer}))
    owner.handle("queue.add", {"media": clip})
    publish()
    tv.fail("SetAVTransportURI", upnp_code=716)
    client.play_queue_item(client.queue_ids()[0])
    assert until(lambda: owner.last_error != "")
    assert owner.room.snapshot()["playback"]["owner"] is None
    assert tv.calls_of("Stop") == []


def test_web_volume_and_mute_reach_the_renderer_and_are_published(service):
    """#3764: web volume and mute work on DLNA through RenderingControl, with read-back state."""
    owner, tv, client, clip, publish = service
    client.login()
    renderer = tv.renderer()
    owner.attach(receiver_ports.make_receiver_port(renderer.key, dlna_by_key={renderer.key: renderer}))
    client.action("volume", value=55)
    assert tv.volume == 55 and client.state()["volume"] == 55
    client.action("mute")  # toggle from GetMute
    assert tv.muted is True and client.state()["muted"] is True
    client.action("mute")
    assert tv.muted is False and client.state()["muted"] is False
    assert [name for name, _ in tv.calls if name == "GetMute"]


def test_web_volume_and_mute_are_409_when_the_renderer_has_no_rendering_control(service):
    owner, _tv, client, _clip, _publish = service
    client.login()
    with FakeDlnaRenderer(name="Bare TV", rendering_control=False) as bare:
        renderer = bare.renderer()
        owner.attach(receiver_ports.make_receiver_port(renderer.key, dlna_by_key={renderer.key: renderer}))
        for action, fields in (("volume", {"value": 30}), ("mute", {})):
            status, data, _ = client.request("POST", "/api/action", {"action": action, **fields})
            assert status == 409, (action, status, data)
        assert bare.calls_of("SetVolume") == [] and bare.calls_of("SetMute") == []
        assert client.state()["volume"] is None and client.state()["muted"] is None


def dlna_position(owner):
    return owner.room.snapshot()["playback"]["position"]


@pytest.mark.parametrize("autonext", [True, False])
def test_a_finished_item_hands_on_to_the_queue_only_with_autoplay(service, autonext):
    """#9947: the fake TV reaches the end by itself; only the status poller can tell."""
    owner, tv, client, clip, publish = service
    client.login()
    second = Path(clip).with_name("Second.mp4")
    second.write_bytes(b"x" * 64)
    client.set_setting("autonext", autonext)
    _status, listed, _ = client.request("POST", "/api/receivers", {"op": "list"})
    row = next(r for r in listed["receivers"] if r["kind"] == "dlna")
    client.request("POST", "/api/receivers", {"op": "select", "id": row["id"]})
    for media in (clip, str(second)):
        assert owner.handle("queue.add", {"media": media})["accepted"]
    publish()
    client.play_queue_item(client.queue_ids()[0])
    assert until(lambda: tv.state == "PLAYING"), "the renderer never started"
    tv.advance(tv.duration - 4)
    assert until(lambda: dlna_position(owner) == tv.duration - 4)
    tv.advance(10)
    if autonext:
        assert until(lambda: len(tv.calls_of("SetAVTransportURI")) == 2 and tv.state == "PLAYING")
        assert until(lambda: owner.room.snapshot()["playback"]["item"] == str(second))
    else:
        assert until(lambda: owner.room.snapshot()["playback"]["status"] == "idle")
        reads = len(tv.calls_of("GetTransportInfo"))  # two more polls find nothing to do
        assert until(lambda: len(tv.calls_of("GetTransportInfo")) >= reads + 2)
        assert len(tv.calls_of("SetAVTransportURI")) == 1 and tv.calls_of("Stop") == []
