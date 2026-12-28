"""#10113: queue downloads in the headless web room slow down while a cast's buffer is thin."""
from types import SimpleNamespace

import pytest

import headless_links
import headless_owner
import headless_portal as hp
import headless_position
import link_acquisition
import portal_uploads
import receiver_ports
import torrent_bandwidth
from test_headless_links import FakeProvider, FakeServer

THIN = str(torrent_bandwidth.WARM_FLOOR_BPS)
DEFAULT = torrent_bandwidth.DEFAULT_DOWNLOAD_LIMIT


class Session:
    """A running 2x transcode that began 100 s into the film."""

    def __init__(self):
        self.state = SimpleNamespace(mode="transcode")
        self.out_time, self.done = 12.0, False

    def progress(self):
        return SimpleNamespace(out_time=self.out_time, done=self.done)

    def stop(self, device, *, send_stop=True):
        return True


def cast(owner, monkeypatch):
    """Bind a real port playing source second 120, with the encoder at second 124."""
    # A stopped playhead clock: the lead is exact however slow the host is.
    monkeypatch.setattr(headless_position, "time", SimpleNamespace(monotonic=lambda: 50.0))
    port = receiver_ports.make_receiver_port("127.0.0.1:1")  # the daemon's own factory
    port._session = Session()
    port.clock.start(100.0, 1000.0, 2.0)
    port.observe({"player_state": "PLAYING", "current_time": 10.0}, True)
    owner._port = port
    monkeypatch.setattr(owner, "own_playback", lambda: True)
    return port


def limit(provider):
    feed = getattr(provider, "playback_state", None)
    return torrent_bandwidth.download_limit_arg(feed() if feed else None)


@pytest.fixture
def room(tmp_path, monkeypatch):
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    monkeypatch.setattr(link_acquisition, "CommandProvider", lambda kinds: FakeProvider(kinds))
    owner = headless_owner.HeadlessOwner()
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        yield owner, served.server.link_readiness_provider
    finally:
        served.close()


def test_served_room_slows_downloads_only_while_the_owned_buffer_is_thin(room, monkeypatch):
    owner, provider = room
    assert limit(provider) == DEFAULT  # no receiver yet
    port = cast(owner, monkeypatch)
    state = provider.playback_state()
    assert state["buffer_s"] == 4.0  # source seconds, not stream seconds
    assert limit(provider) == THIN
    port._session.out_time = 40.0
    assert limit(provider) == DEFAULT  # recovered


def test_a_receiver_quiet_through_steady_play_stays_measured(room, monkeypatch):
    """Cast receivers report changes only, so an old report must not switch the throttle off."""
    owner, provider = room
    port = cast(owner, monkeypatch)
    later = SimpleNamespace(monotonic=lambda: 110.0)  # a minute with no new report
    monkeypatch.setattr(headless_position, "time", later)
    port._session.out_time = 74.0  # at 2x: played to source second 240, encoded to 248
    assert provider.playback_state()["buffer_s"] == 8.0
    assert limit(provider) == THIN


@pytest.mark.parametrize("change", [
    lambda owner, port: port.observe({"player_state": "PAUSED", "current_time": 10.0}, True),
    lambda owner, port: setattr(port._session, "done", True),
    lambda owner, port: setattr(port._session.state, "mode", "direct"),
    lambda owner, port: port._loaded.clear(),
    lambda owner, port: port.clock.clear(),
    lambda owner, port: setattr(owner, "own_playback", lambda: False),
], ids=["paused", "encoded", "direct", "loading", "no-clock", "not-ours"])
def test_served_room_keeps_the_default_without_measured_owned_playback(room, monkeypatch, change):
    owner, provider = room
    port = cast(owner, monkeypatch)
    assert limit(provider) == THIN
    change(owner, port)
    assert limit(provider) == DEFAULT


def test_every_provider_the_daemon_publishes_keeps_the_telemetry(tmp_path, monkeypatch):
    """A worker that qualifies later replaces the provider; it must not lose the feed."""
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    owner = headless_owner.HeadlessOwner()
    cast(owner, monkeypatch)
    server = FakeServer()
    ready = [False]
    attached = headless_links.DaemonLinks(
        server, tmp_path, {"portal_link_youtube": True},
        provider_factory=lambda kinds: FakeProvider(kinds, ready=ready[0], search=ready[0]),
        playback=owner.bound_port)
    attached.attach()
    first = server.link_readiness_provider
    assert limit(first) == THIN
    ready[0] = True
    assert attached.refresh_readiness() == "ready"
    assert server.link_readiness_provider is not first
    assert limit(server.link_readiness_provider) == THIN
    ready[0] = False
    monkeypatch.setattr(server.link_jobs, "capabilities", lambda: {"youtube": False})
    ready[0] = True
    seen = []
    monkeypatch.setattr(server.link_jobs, "rebind_idle_provider", lambda new: seen.append(new) or True)
    assert attached.refresh_readiness() == "ready"
    assert [limit(new) for new in seen] == [THIN]
    attached.close()
