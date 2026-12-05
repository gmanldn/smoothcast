"""The headless daemon sees and controls another app's cast (#3920).

Regressed in the GTK cutover 9843da856, which deleted the desktop's external
observation with no daemon replacement. Fakes only: no receiver, no LAN.
"""
from __future__ import annotations

import http.client
import json
from types import SimpleNamespace

import pytest

import cast_receiver_port
import dlna
import dlna_receiver_port
import headless_external as he
import headless_owner
import headless_portal as hp
import settings_catalog
from config_defaults import DEFAULTS
from portal_errors import PortalRequestError

YOUTUBE = {
    "player_state": "PLAYING", "current_time": 61.0, "duration": 600.0,
    "content_id": "dQw4w9WgXcQ", "display_name": "YouTube", "app_id": "233637DE",
    "title": "Never Gonna Give You Up", "volume_level": 0.4, "volume_muted": False,
    "supported_media_commands": 3, "stream_type": "BUFFERED", "content_type": "video/mp4",
    "media_metadata": {"title": "Never Gonna Give You Up", "images": [{"url": "https://i.ytimg.com/a.jpg"}]},
}


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class FakePort:
    """A bound receiver showing someone else's media; records transport sent to it."""

    def __init__(self, name="192.168.1.20:8009", info=None):
        self.name, self.host = name, "192.168.1.20"
        self.info = dict(YOUTUBE) if info is None else info
        self.sent = []
        self.loaded = []

    def external_info(self):
        return self.info

    def control_external(self, command, value=None):
        self.sent.append((command, value) if value is not None else (command,))
        return True

    def load(self, media, start=0.0):
        self.loaded.append(media)
        return True

    def pause(self):
        raise AssertionError("our session transport must not run for external media")

    resume = stop = pause

    def seek(self, position):
        raise AssertionError("our session seek must not run for external media")

    def set_volume(self, level):
        self.sent.append(("volume", level))
        return True


# -- model: samples in, contract out ----------------------------------------------
def test_external_cast_publishes_the_full_contract():
    model = he.ExternalPlayback(clock=Clock())
    assert model.observe("tv", YOUTUBE, ours=False) is True
    snap = model.snapshot()
    assert set(he.CONTRACT_KEYS) <= set(snap)
    assert snap["title"] == "Never Gonna Give You Up"
    assert snap["app"] == "YouTube"
    assert snap["art"] == "https://i.ytimg.com/a.jpg"
    assert snap["position"] == pytest.approx(61.0, abs=1.0)
    assert snap["duration"] == 600.0 and snap["duration_provenance"] == "receiver"
    assert snap["duration_label"] == "10:00"
    assert snap["paused"] is False
    assert (snap["can_pause"], snap["can_seek"], snap["can_stop"]) == (True, True, True)
    assert snap["volume"] == 40 and snap["receiver"] == "tv"


def test_unknown_fields_are_null_and_paused_is_reported():
    model = he.ExternalPlayback(clock=Clock())
    model.observe("tv", {"player_state": "PAUSED", "current_time": 5.0}, ours=False)
    snap = model.snapshot()
    assert snap["paused"] is True
    assert (snap["title"], snap["app"], snap["art"], snap["duration"], snap["volume"]) == (None,) * 5
    assert snap["duration_provenance"] == "unknown" and snap["duration_label"] == "Length unknown"
    assert snap["can_seek"] is False  # no receiver-reported length: never seekable


def test_display_clock_is_smooth_while_playing_and_frozen_when_paused(monkeypatch):
    import position_tracker
    now = [1000.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    model = he.ExternalPlayback(clock=Clock())
    model.observe("tv", YOUTUBE, ours=False)
    now[0] += 2.5
    assert model.snapshot()["position"] == pytest.approx(63.5)
    model.observe("tv", {**YOUTUBE, "player_state": "PAUSED", "current_time": 70.0}, ours=False)
    now[0] += 10
    assert model.snapshot()["position"] == pytest.approx(70.0)


def test_a_repeated_cached_sample_keeps_the_running_clock(monkeypatch):
    import position_tracker
    now = [1000.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    model = he.ExternalPlayback(clock=Clock())
    model.observe("tv", YOUTUBE, ours=False)
    now[0] += 3
    model.observe("tv", dict(YOUTUBE), ours=False)  # the same pushed sample again
    assert model.snapshot()["position"] == pytest.approx(64.0)
    model.observe("tv", {**YOUTUBE, "current_time": 200.0}, ours=False)  # a seek elsewhere
    assert model.snapshot()["position"] == pytest.approx(200.0)


@pytest.mark.parametrize("url, published", [
    ("https://i.ytimg.com/vi/x/hq.jpg?sig=1", True), ("http://i.ytimg.com/a.jpg", False),
    ("https://192.168.1.4/a.jpg", False), ("https://nas.local/a.jpg", False),
    ("https://user:pw@img.example.com/a.jpg", False), ("https://[fe80::1]/a.jpg", False),
    ("https://localhost/a.jpg", False),
])
def test_artwork_is_only_a_public_https_url(url, published):
    model = he.ExternalPlayback(clock=Clock())
    model.observe("tv", {**YOUTUBE, "media_metadata": {"images": [{"url": url}]}}, ours=False)
    assert model.snapshot()["art"] == (url if published else None)


def test_capabilities_follow_receiver_evidence_only():
    assert he.capabilities({**YOUTUBE, "supported_media_commands": 0}, "receiver") == (False, False)
    assert he.capabilities({**YOUTUBE, "stream_type": "LIVE"}, "receiver") == (True, False)
    assert he.capabilities({"current_time": 3.0}, "provider") == (True, False)
    assert he.capabilities({"current_time": 3.0, "duration": 9.0}, "receiver") == (True, True)


def test_idle_offline_and_our_own_playback_are_never_external():
    clock = Clock()
    model = he.ExternalPlayback(clock=clock)
    for info in (None, {}, {"player_state": "IDLE"}, {"player_state": "UNKNOWN", "app_id": "X"}):
        model.observe("tv", info, ours=False)
        assert model.snapshot() is None
    ours = {**YOUTUBE, "content_id": "http://192.168.1.5:8000/live.m3u8", "display_name": "Default Media Receiver"}
    model.observe("tv", ours, ours=True)
    assert model.snapshot() is None
    clock.now += 60  # our stop/finish was long ago, but the receiver still shows our stream
    model.observe("tv", ours, ours=False)
    assert model.snapshot() is None
    model.observe("tv", YOUTUBE, ours=False)  # another sender replaced it
    assert model.snapshot()["app"] == "YouTube"


def test_content_less_sample_right_after_our_playback_is_ours_until_grace_ends():
    clock = Clock()
    model = he.ExternalPlayback(clock=clock)
    renderer = {"player_state": "PLAYING", "current_time": 1.0, "duration": 30.0}  # DLNA: no content id
    model.observe("tv", renderer, ours=True)
    model.observe("tv", renderer, ours=False)
    assert model.snapshot() is None
    clock.now += he.OWN_GRACE + 0.1
    model.observe("tv", renderer, ours=False)
    assert model.snapshot() is not None


def test_late_receiver_duration_does_not_rewind_cached_position(monkeypatch):
    import position_tracker
    now = [1000.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    model = he.ExternalPlayback(clock=Clock())
    sample = {k: v for k, v in YOUTUBE.items() if k != "duration"}
    model.observe("tv", sample, ours=False)
    now[0] += 4
    assert model.snapshot()["position"] == pytest.approx(65.0)
    assert model.observe("tv", {**sample, "duration": 600.0}, ours=False)
    snap = model.snapshot()
    assert snap["position"] == pytest.approx(65.0)
    assert snap["duration"] == 600.0
    assert snap["duration_provenance"] == "receiver"
    now[0] += 1
    assert model.snapshot()["position"] == pytest.approx(66.0)
    model.observe("tv", {**sample, "duration": 600.0, "current_time": 0.0}, ours=False)
    assert model.snapshot()["position"] == pytest.approx(0.0)


@pytest.mark.parametrize("state", ["PAUSED", "BUFFERING"])
def test_external_stationary_seek_pushes_new_position(state):
    model = he.ExternalPlayback(clock=Clock())
    port = FakePort(info={**YOUTUBE, "player_state": state})
    frames = []
    watch = he.ExternalWatch(model, lambda: port, lambda: False,
                             lambda: frames.append(model.snapshot()))
    assert watch.tick()
    port.info = {**port.info, "current_time": 0.0}
    assert watch.tick()
    assert frames[-1]["position"] == 0.0
    if state == "PAUSED":
        assert not watch.tick()


def test_external_new_session_reanchors_even_with_same_position(monkeypatch):
    import position_tracker
    now = [1000.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    model = he.ExternalPlayback(clock=Clock())
    sample = {**YOUTUBE, "media_session_id": 1}
    model.observe("tv", sample, ours=False)
    now[0] += 4
    model.observe("tv", {**sample, "media_session_id": 2}, ours=False)
    assert model.snapshot()["position"] == pytest.approx(61.0)


def test_a_playhead_tick_alone_is_not_a_contract_change():
    model = he.ExternalPlayback(clock=Clock())
    assert model.observe("tv", YOUTUBE, ours=False) is True
    assert model.observe("tv", {**YOUTUBE, "current_time": 62.0}, ours=False) is False
    assert model.observe("tv", {**YOUTUBE, "player_state": "PAUSED"}, ours=False) is True


# -- optional duration lookups (room settings) --------------------------------------
class Provider:
    def __init__(self):
        self.calls = []

    def youtube_duration(self, video_id, cancelled):
        self.calls.append(("youtube", video_id))
        return 212.0

    def title_duration(self, query, cancelled):
        self.calls.append(("title", query))
        return 5400.0


def _lookup_model(cfg, provider):
    published = []
    model = he.ExternalPlayback(cfg=lambda: cfg, provider=lambda: provider, clock=Clock(),
                                on_change=lambda: published.append(1))
    pending = []
    model._submit = lambda work, done: pending.append((work, done)) or True
    return model, pending, published


def test_external_film_release_resolves_before_network_and_remains_display_only():
    model = he.ExternalPlayback()
    sample = {
        "player_state": "PLAYING", "current_time": 47 * 60 + 17,
        "title": "The.Man.Who.Skied.Down.Everest.1975.1080p.BluRay.x264.AAC-[YTS.MX].mp4",
        "display_name": "Default Media Receiver", "supported_media_commands": 3,
    }
    model.observe("receiver", sample, ours=False)
    snap = model.snapshot()
    assert snap["duration"] == 86 * 60
    assert snap["duration_label"] == "1:26:00 (estimated)"
    assert snap["duration_provenance"] == "estimate"
    assert snap["can_seek"] is False
    model.observe("receiver", {**sample, "duration": 84 * 60}, ours=False)
    assert model.snapshot()["duration_provenance"] == "receiver"
    assert model.snapshot()["duration"] == 84 * 60
    for changed in ({"current_time": 90 * 60}, {"stream_type": "LIVE"},
                    {"title": sample["title"].replace("1975", "1976")}):
        model.observe("receiver", {**sample, **changed}, ours=False)
        assert model.snapshot()["duration"] is None


def test_youtube_duration_lookup_fills_a_missing_length_as_an_estimate():
    provider = Provider()
    model, pending, published = _lookup_model({}, provider)  # defaults: both lookups on
    sample = {k: v for k, v in YOUTUBE.items() if k != "duration"}
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["duration_provenance"] == "unknown"
    work, done = pending.pop()
    work()
    done()
    snap = model.snapshot()
    assert provider.calls == [("youtube", "dQw4w9WgXcQ")]
    assert snap["duration"] == 212.0 and snap["duration_provenance"] == "provider"
    assert snap["duration_label"] == "3:32 (estimated)"
    assert snap["can_seek"] is False  # an estimate never grants seek
    assert published == [1]


def test_title_lookup_estimates_a_film_and_both_settings_turn_lookups_off():
    film = {"player_state": "PLAYING", "current_time": 10.0, "title": "Heat (1995)",
            "display_name": "Netflix", "content_id": "netflix-80012"}
    provider = Provider()
    model, pending, _ = _lookup_model({}, provider)
    model.observe("tv", film, ours=False)
    work, done = pending.pop()
    work()
    done()
    assert provider.calls == [("title", ("film", "heat", 1995, 0))]
    assert model.snapshot()["duration_provenance"] == "provider"

    off = {"external_duration_lookup": False, "external_title_duration_lookup": False}
    provider = Provider()
    model, pending, _ = _lookup_model(off, provider)
    model.observe("tv", film, ours=False)
    model.observe("tv", {k: v for k, v in YOUTUBE.items() if k != "duration"}, ours=False)
    assert pending == [] and provider.calls == []


def test_both_lookup_settings_are_web_room_settings_on_by_default():
    for key in ("external_duration_lookup", "external_title_duration_lookup"):
        assert DEFAULTS[key] is True
        assert settings_catalog.HOST_CONTROLS[key]["default"] is True
        assert settings_catalog.host_setting_values({})[key] is True
        assert settings_catalog.validate_host_setting(key, False) == (key, False)


# -- owner: transport acts on the external session ----------------------------------
def _owner_with_external(info=None):
    owner = headless_owner.HeadlessOwner()
    port = FakePort(info=info)
    assert owner.attach(port)
    owner.external.observe(port.name, port.info, ours=owner.own_playback())
    return owner, port


@pytest.mark.parametrize("command, args, sent", [
    ("pause", {}, ("pause",)), ("resume", {}, ("resume",)), ("stop", {}, ("stop",)),
    ("seek", {"position": 120.0}, ("seek", 120.0)),
])
def test_transport_routes_to_the_receiver_without_claiming_the_room(command, args, sent):
    owner, port = _owner_with_external()
    pokes = []
    owner.external_poke = lambda: pokes.append(1)
    assert owner.handle(command, args) == {"accepted": True, "command": command}
    assert port.sent == [sent] and pokes == [1]
    assert owner.room.snapshot()["playback"]["owner"] is None  # never claimed


def test_external_seek_is_refused_without_receiver_seek_evidence():
    owner, port = _owner_with_external({**YOUTUBE, "supported_media_commands": 1})
    assert owner.handle("seek", {"position": 5.0})["reason"] == "not_seekable"
    assert port.sent == []


def test_external_transport_works_after_our_own_item_finished():
    owner = headless_owner.HeadlessOwner()
    port = FakePort()
    owner.attach(port)
    assert owner.handle("play", {"media": "/m/a.mkv"})["accepted"]
    owner._send("stop")  # finished, nothing next: the room stays core-owned but idle
    assert owner.room.snapshot()["playback"]["owner"] == "core"
    owner.external.observe(port.name, {**YOUTUBE, "content_id": "other"}, ours=owner.own_playback())
    assert owner.handle("pause", {}) == {"accepted": True, "command": "pause"}
    assert port.sent == [("pause",)]


def test_without_external_playback_transport_is_still_refused():
    owner = headless_owner.HeadlessOwner()
    port = FakePort()
    owner.attach(port)
    assert owner.handle("pause", {})["reason"] == "not_playing"
    assert port.sent == []


def test_recovery_never_reclaims_a_receiver_another_app_is_using():
    owner, _port = _owner_with_external()
    assert owner._recovery_facts(False)["external"] is True


# -- headless status payload and endpoints ---------------------------------------------
def _host(info=None):
    owner = headless_owner.HeadlessOwner()
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    port = FakePort(info=info)
    owner.attach(port)
    return host, port


def test_status_payload_carries_the_external_contract():
    host, port = _host()
    assert host.status()["external"] is None and host.status()["state"] == "IDLE"
    assert host.external_watch.tick() is True
    status = host._portal_handle("status", {})
    assert status["state"] == "EXTERNAL"
    assert status["state_label"] == "External playback"
    assert status["active"] is False and host.now_playing is None  # never our session
    external = status["external"]
    assert set(he.CONTRACT_KEYS) <= set(external)
    assert external["receiver"] == port.name and external["app"] == "YouTube"
    assert status["title"] == external["title"] and status["can_seek"] is True
    assert status["can_play_pause"] is True and status["duration"] == 600.0
    port.info = {"player_state": "IDLE"}
    host.external_watch.tick()
    assert host.status()["external"] is None and host.status()["state"] == "IDLE"


def test_portal_transport_endpoints_act_on_the_external_session():
    host, port = _host()
    host.external_watch.tick()
    host._portal_handle("play_pause", {})
    host._portal_handle("seek", {"value": 30})
    host._portal_handle("volume", {"value": 25})
    host._portal_handle("stop", {})
    assert port.sent == [("pause",), ("seek", 30.0), ("volume", 0.25), ("stop",)]
    port.info = {**YOUTUBE, "player_state": "PAUSED"}
    host.external_watch.tick()
    host._portal_handle("play_pause", {})
    assert port.sent[-1] == ("resume",)
    port.info = {**YOUTUBE, "supported_media_commands": 1}
    host.external_watch.tick()
    with pytest.raises(PortalRequestError) as err:
        host._portal_handle("seek", {"value": 30})
    assert err.value.status == 409


def test_our_own_cast_wins_over_an_external_sample():
    host, port = _host()
    host.external_watch.tick()
    assert host.owner.handle("play", {"media": "/m/film.mkv"})["accepted"]
    host.external_watch.tick()
    status = host.status()
    assert status["state"] == "PLAYING" and status["external"] is None
    assert port.loaded == ["/m/film.mkv"]


def test_served_room_status_endpoint_shows_the_external_cast():
    owner = headless_owner.HeadlessOwner()
    port = FakePort()
    owner.attach(port)
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        served.host.external_watch.tick()  # publishes

        def call(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
            head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                    "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
            conn.request(method, path, json.dumps(body) if body is not None else None, head)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")
        status, _data, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
        assert status == 200
        status, data, _ = call("GET", "/api/status", cookie=cookie.split(";", 1)[0])
        assert status == 200
        state = data["state"]
        assert state["state"] == "EXTERNAL"
        assert state["external"]["title"] == "Never Gonna Give You Up"
        assert set(he.CONTRACT_KEYS) <= set(state["external"])
    finally:
        served.close()


# -- receiver ports ------------------------------------------------------------------
def test_cast_port_observes_without_launching_an_app_and_backs_off(monkeypatch):
    import castctl
    import pychromecast
    launched, dialled = [], []
    fake_cast = SimpleNamespace(wait=lambda timeout: None, start_app=launched.append)

    def from_host(*_a, **_k):
        dialled.append(1)
        return fake_cast
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host", from_host)
    routed = []
    monkeypatch.setattr(castctl, "set_backend", lambda backend: routed.append("backend"))
    monkeypatch.setattr(castctl, "set_cast_helper", lambda builder: routed.append("helper"))
    monkeypatch.setattr(castctl, "info", lambda device, timeout=8: dict(YOUTUBE))
    commands = []
    monkeypatch.setattr(castctl, "command", lambda device, *args, **_k: commands.append(args) or (True, ""))
    backend = SimpleNamespace(scan=lambda timeout=0: [SimpleNamespace(name="Lounge TV")], close=lambda: None)
    port = cast_receiver_port.CastReceiverPort("192.168.1.20:8009", backend_factory=lambda d: backend)
    assert port.external_info()["display_name"] == "YouTube"
    assert launched == []  # observing never replaces the other app
    assert port.audio()["volume"] == 40
    assert port.control_external("pause") and port.control_external("seek", 12.5)
    assert port.control_external("resume") and port.control_external("stop")
    assert not port.control_external("seek", float("nan"))
    assert port.control_external("volume", 0.3) and port.control_external("mute", True)
    assert commands == [("pause",), ("seek", "12.5"), ("play",), ("stop",), ("volume", "30"),
                        ("volumemute", "true")]
    assert launched == [] and routed == []  # an observer never takes process-wide routing
    port._connect()  # our own LOAD path still launches the media receiver, once
    port._connect()
    assert launched == [cast_receiver_port.DEFAULT_APP] and routed == ["backend", "helper"]

    down = cast_receiver_port.CastReceiverPort("192.168.1.21:8009", backend_factory=lambda d: backend)
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host",
                        lambda *_a, **_k: (_ for _ in ()).throw(OSError("unreachable")))
    assert down.external_info(now=10.0) is None
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host", from_host)
    assert down.external_info(now=11.0) is None  # backing off: not dialled again
    assert down.external_info(now=10.0 + cast_receiver_port.ATTACH_RETRY) is not None


def _renderer():
    return dlna.Renderer(location="http://192.168.1.30/d.xml", transport_url="http://192.168.1.30/t",
                         transport_service="urn:schemas-upnp-org:service:AVTransport:1",
                         name="Bedroom TV", host="192.168.1.30", model="TV")


def test_dlna_port_observes_another_control_point_and_controls_its_transport(monkeypatch):
    port = dlna_receiver_port.DlnaReceiverPort(_renderer())
    monkeypatch.setattr(dlna, "info", lambda renderer, **_k: {
        "player_state": "PLAYING", "title": "Bedroom TV", "current_time": 4.0, "duration": 90.0})
    info = port.external_info()
    assert info["player_state"] == "PLAYING" and "title" not in info  # renderer name is not a title
    calls = []
    for name in ("pause", "play", "stop", "seek"):
        monkeypatch.setattr(dlna, name, lambda renderer, *args, _n=name: calls.append((_n, *args)))
    assert port.control_external("pause") and port.control_external("resume")
    assert port.control_external("seek", 30.0) and port.control_external("stop")
    assert not port.control_external("seek", -1.0)
    assert calls == [("pause",), ("play",), ("seek", 30.0), ("stop",)]
    port._session = object()  # a session kept after our item finished must not blind observation
    assert port.external_info()["player_state"] == "PLAYING"


def test_watch_reads_only_a_cached_status_while_our_own_media_plays():
    reads = []
    model = he.ExternalPlayback(clock=Clock())

    class Renderer(FakePort):
        def external_info(self):
            reads.append(self.name)
            return self.info
    port = Renderer()
    ours = [True]
    watch = he.ExternalWatch(model, lambda: port, lambda: ours[0], lambda: None)
    watch.tick()
    assert reads == [] and model.snapshot() is None  # DLNA's own poller reads it
    port.EXTERNAL_READ_IS_CACHED = True
    watch.tick()
    assert reads == [port.name] and model.snapshot() is None  # read, but ours
    ours[0] = False
    del port.EXTERNAL_READ_IS_CACHED
    port.info = {**YOUTUBE, "content_id": "other"}
    watch.tick()
    assert model.snapshot()["app"] == "YouTube"


def test_cast_status_carries_what_external_playback_shows():
    from unittest import mock

    from pychromecast_backend import PyChromecastBackend
    backend = PyChromecastBackend(discover=lambda **_k: None, connect_from_host=mock.Mock())
    media = SimpleNamespace(
        player_state="PLAYING", current_time=3.0, duration=90.0, content_id="abc",
        idle_reason=None, media_session_id=4, volume_level=1.0, volume_muted=False,
        stream_type="BUFFERED", content_type="video/mp4", supported_media_commands=15,
        media_metadata={"title": "Clip", "seriesTitle": "Show", "season": 2, "episode": 3,
                        "images": [{"url": "file:///x"}, {"url": "https://img/a.jpg"}],
                        "customData": {"token": "private"}})
    status = backend._status_dict(media, SimpleNamespace(app_id="233637DE", display_name=" YouTube ",
                                                         volume_level=0.5, volume_muted=False))
    assert status["display_name"] == "YouTube" and status["supported_media_commands"] == 15
    assert (status["stream_type"], status["content_type"]) == ("BUFFERED", "video/mp4")
    assert status["media_metadata"] == {"title": "Clip", "seriesTitle": "Show", "season": 2,
                                        "episode": 3, "images": [{"url": "https://img/a.jpg"}]}
    bare = backend._status_dict(SimpleNamespace(player_state="IDLE"), SimpleNamespace(app_id=None))
    assert not {"display_name", "stream_type", "media_metadata", "supported_media_commands"} & set(bare)
    backend.close()


# -- no receiver configured: discovered receivers are observed (#3920 field data) -----
class Observer(FakePort):
    def __init__(self, name, info):
        super().__init__(name=name, info=info)
        self.released = 0

    def close_idle(self):
        self.released += 1


def _unconfigured_host(ports):
    made = {}

    def factory(kind, device):
        key = f"{device.host}:{device.port}" if kind == "cast" else device.key
        made[key] = ports[key]
        return ports[key]
    owner = headless_owner.HeadlessOwner()  # no receiver attached: "none_configured"
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None, observer_factory=factory)
    host.external_watch._discovered = lambda: (
        [SimpleNamespace(host="192.168.1.20", port=8009, name="Kitchen"),
         SimpleNamespace(host="192.168.1.21", port=8009, name="Lounge TV")],
        [SimpleNamespace(key="DLNA · Bedroom · 192.168.1.30", name="Bedroom")])
    return host, made


def test_external_cast_is_reported_with_no_receiver_configured():
    lounge = Observer("192.168.1.21:8009", dict(YOUTUBE))
    ports = {"192.168.1.20:8009": Observer("192.168.1.20:8009", {"player_state": "IDLE"}),
             "192.168.1.21:8009": lounge,
             "DLNA · Bedroom · 192.168.1.30": Observer("b", {"player_state": "IDLE"})}
    host, made = _unconfigured_host(ports)
    assert host.owner.bound_port() is None
    assert host.external_watch.tick() is True
    status = host._portal_handle("status", {})
    assert status["state"] == "EXTERNAL" and status["receiver"] == ""
    assert status["external"]["receiver"] == "Lounge TV"
    assert status["external"]["app"] == "YouTube" and status["volume"] == 40
    assert set(made) == set(ports)  # every discovered receiver is observed
    host._portal_handle("play_pause", {})
    host._portal_handle("volume", {"value": 20})
    host._portal_handle("seek", {"value": 5})
    host._portal_handle("mute", {})
    assert lounge.sent == [("pause",), ("volume", 0.2), ("seek", 5.0), ("mute", True)]
    lounge.info = {"player_state": "IDLE"}
    host.external_watch.tick()
    assert host.status()["state"] == "IDLE" and host.status()["external"] is None
    with pytest.raises(PortalRequestError) as err:
        host._portal_handle("play_pause", {})
    assert err.value.status == 409  # nothing to control: refused honestly


def test_a_discovered_dlna_renderer_playing_elsewhere_is_reported():
    bedroom = Observer("DLNA · Bedroom · 192.168.1.30",
                       {"player_state": "PAUSED", "current_time": 12.0, "duration": 300.0, "title": "Song"})
    ports = {"192.168.1.20:8009": Observer("a", {"player_state": "IDLE"}), "192.168.1.21:8009": Observer("b", {"player_state": "IDLE"}),
             "DLNA · Bedroom · 192.168.1.30": bedroom}
    host, _made = _unconfigured_host(ports)
    host.external_watch.tick()
    external = host.status()["external"]
    assert external["receiver"] == "Bedroom" and external["paused"] is True
    assert external["title"] == "Song" and external["can_seek"] is True
    host._portal_handle("play_pause", {})
    assert bedroom.sent == [("resume",)]


def test_the_receiver_already_showing_media_survives_the_observer_cap():
    """Discovery order must never evict the receiver that is actually playing.

    A home with more receivers than ``MAX_OBSERVED`` used to truncate the freshly
    discovered list, so the receiver already showing another app's cast could be
    released and the Live card cleared even though it was still playing.
    """
    class Counting(FakePort):
        def __init__(self, name, info=None):
            super().__init__(name=name, info=info)
            self.reads = 0

        def external_info(self):
            self.reads += 1
            return self.info

    playing = {"player_state": "PLAYING", "current_time": 5.0,
               "duration": 600.0, "title": "Some Film"}
    idle = {"player_state": "IDLE"}
    devices = [SimpleNamespace(name=f"r{i}", host=f"192.168.1.{10 + i}", port=8009)
               for i in range(12)]
    keys = {device.name: f"{device.host}:8009" for device in devices}
    ports = {}
    first = devices[:8]
    later = [device for device in devices if device.name != "r7"] + [devices[7]]  # r7 last
    discoveries = [first, later]

    def observer(_kind, device):
        info = playing if device.name == "r7" else idle
        return ports.setdefault(device.name, Counting(keys[device.name], info))

    model = he.ExternalPlayback(clock=Clock())
    watch = he.ExternalWatch(model, lambda: None, lambda: False, lambda: None,
                             discovered=lambda: (discoveries.pop(0) if discoveries else devices, ()),
                             observer=observer)
    assert watch.tick()
    assert model.receiver() == keys["r7"]
    # r7 is now last in discovery order; the cap must still keep it observed.
    assert watch.tick()
    assert model.receiver() == keys["r7"]
    assert ports["r7"].reads >= 2
    assert len(watch._observers) == he.ExternalWatch.MAX_OBSERVED


def test_observers_are_released_once_a_receiver_is_bound_and_gone_ones_retired():
    ports = {"192.168.1.20:8009": Observer("a", {"player_state": "IDLE"}), "192.168.1.21:8009": Observer("b", {"player_state": "IDLE"}),
             "DLNA · Bedroom · 192.168.1.30": Observer("c", {"player_state": "IDLE"})}
    host, _made = _unconfigured_host(ports)
    host.external_watch.tick()
    host.external_watch._discovered = lambda: ([SimpleNamespace(host="192.168.1.20", port=8009, name="K")], [])
    host.external_watch.tick()
    assert ports["192.168.1.21:8009"].released == 1 and ports["192.168.1.20:8009"].released == 0
    host.owner.attach(FakePort(info={"player_state": "IDLE"}))
    host.external_watch.tick()
    assert ports["192.168.1.20:8009"].released == 1
    assert host.external_watch.port_for("192.168.1.20:8009") is None


def test_external_buffering_and_rate_are_preserved(monkeypatch):
    import position_tracker
    now = [1000.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    model = he.ExternalPlayback(clock=Clock())
    model.observe("tv", {**YOUTUBE, "playback_rate": 2.0}, ours=False)
    now[0] += 3
    assert model.snapshot()["position"] == pytest.approx(67.0)
    assert model.snapshot()["rate"] == 2.0
    model.observe("tv", {**YOUTUBE, "player_state": "BUFFERING", "current_time": 67.0},
                  ours=False)
    now[0] += 5
    assert model.snapshot()["buffering"] is True
    assert model.snapshot()["position"] == pytest.approx(67.0)


def test_late_short_runtime_cannot_rewind_repeated_cached_sample(monkeypatch):
    import position_tracker
    now = [1000.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    model, pending, _ = _lookup_model({}, Provider())
    sample = {k: v for k, v in YOUTUBE.items() if k != "duration"}
    model.observe("tv", sample, ours=False)
    now[0] += 200
    work, done = pending.pop()
    work()
    done()
    assert model.snapshot()["position"] == pytest.approx(261.0)
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["position"] == pytest.approx(261.0)
    assert model.snapshot()["duration"] is None


def test_cached_bare_external_title_publishes_runtime_without_network():
    """A known film must update Live without a provider or a new receiver sample."""
    import tempfile
    from pathlib import Path
    from media_knowledge import MediaKnowledge, identity_key

    with tempfile.TemporaryDirectory() as root:
        cache = MediaKnowledge(Path(root) / "metadata.sqlite3")
        cache.put(identity_key(query=("film", "deadpool", 2016, 0)), 6480)
        pending, published = [], []
        model = he.ExternalPlayback(
            cfg=lambda: {"external_duration_lookup": False, "external_title_duration_lookup": False},
            submit=lambda work, done: pending.append((work, done)) or True,
            on_change=lambda: published.append(model.snapshot()))
        model.duration_cache = MediaKnowledge(cache.path)
        sample = {"player_state": "PLAYING", "title": "Deadpool",
                  "stream_type": "LIVE", "current_time": 120.0}
        model.observe("tv", sample, ours=False)
        assert model.snapshot()["duration"] is None
        while pending:
            work, done = pending.pop(0)
            work()
            done()
        snap = model.snapshot()
        assert snap["duration"] == 6480
        assert snap["duration_label"] == "1:48:00 (estimated)"
        assert snap["position"] >= 120
        assert not snap["can_seek"]
        assert published[-1]["duration"] == 6480


def test_a_bound_cached_receiver_idles_at_the_active_cadence():
    """A phone's new cast must reach Live within one interval, not five.

    The bound Cast receiver's status read is a push cache, so an idle read costs no
    receiver I/O; DLNA and unbound receivers keep the cheap 5 s idle cadence.
    """
    model = he.ExternalPlayback(clock=Clock())
    port = FakePort()
    watch = he.ExternalWatch(model, lambda: port, lambda: False, lambda: None)
    assert watch.next_interval() == he.IDLE_INTERVAL
    port.EXTERNAL_READ_IS_CACHED = True
    assert he.BOUND_IDLE_INTERVAL == he.ACTIVE_INTERVAL == 1.5
    assert watch.next_interval() == he.BOUND_IDLE_INTERVAL
    assert watch.next_interval() == he.BOUND_IDLE_INTERVAL


def test_mirroring_never_invents_a_source_timeline(tmp_path):
    from media_knowledge import MediaKnowledge, identity_key

    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    cache.put(identity_key(query=("film", "deadpool", 2016, 0)), 6480)
    pending, published = [], []
    model = he.ExternalPlayback(
        submit=lambda work, done: pending.append((work, done)) or True,
        on_change=lambda: published.append(model.snapshot()))
    model.duration_cache = cache
    sample = {"player_state": "PLAYING", "title": "Chrome tab casting",
              "display_name": "Chrome Mirroring", "stream_type": "LIVE",
              "current_time": 50.0}
    model.observe("tv", sample, ours=False)
    snap = model.snapshot()
    assert snap["duration"] is None and snap["duration_label"] == "Tab mirroring"
    assert not pending and not snap["can_seek"]
    model.observe("tv", {**sample, "media_metadata": {"title": "Deadpool (2016)"}}, ours=False)
    while pending:
        work, done = pending.pop(0)
        work()
        done()
    snap = model.snapshot()
    assert snap["title"] == "Deadpool (2016)"
    assert snap["duration_label"] == "1:48:00 film runtime (estimated)"
    assert snap["duration"] is None and not snap["can_seek"]
    assert snap["position"] >= 50
    assert published[-1]["duration_label"] == snap["duration_label"]
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["duration_label"] == "Tab mirroring"


def test_headless_nested_title_survives_generic_receiver_and_late_runtime():
    provider = Provider()
    model, pending, published = _lookup_model({}, provider)
    sample = {"player_state": "PLAYING", "current_time": 10.0,
              "title": "Default Media Receiver", "display_name": "Default Media Receiver",
              "media_session_id": 1, "content_id": "opaque-external-content",
              "media_metadata": {"title": "2001.A.Space.Odyssey.1968.1080p.mkv"}}
    model.observe("tv", sample, ours=False)
    assert "2001" in model.snapshot()["title"]
    assert model.snapshot()["duration"] is None
    work, done = pending.pop()
    work()
    done()
    snap = model.snapshot()
    assert provider.calls == [("title", ("film", "2001 a space odyssey", 1968, 0))]
    assert snap["duration"] == 5400.0 and snap["duration_provenance"] == "provider"
    assert snap["position"] >= 10.0 and not snap["can_seek"]
    assert published == [1]
    model.observe("tv", {**sample, "player_state": "IDLE"}, ours=False)
    assert model.snapshot() is None


def test_receiver_metadata_title_beats_opaque_transport_title_on_first_sample():
    model = he.ExternalPlayback()
    sample = {**YOUTUBE, "title": "e4a1f8c0980a4c72ad113b95d39f990f",
              "content_id": "e4a1f8c0980a4c72ad113b95d39f990f",
              "media_metadata": {"title": "The Iron Giant (1999)"}}
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["title"] == "The Iron Giant (1999)"
    assert he.playback_state.external_title_query(sample) == ("film", "the iron giant", 1999, 0)


def test_mirror_sender_status_title_on_first_sample_without_catalogue():
    from types import SimpleNamespace
    from pychromecast_backend import PyChromecastBackend
    media = SimpleNamespace(player_state="PLAYING", current_time=14.0,
                            stream_type="LIVE", media_metadata={"title": "Chrome tab casting"})
    cast = SimpleNamespace(display_name="Chrome Mirroring",
                           status_text="Casting: The Iron Giant (1999)")
    info = PyChromecastBackend._status_dict(None, media, cast)
    assert info["status_text"] == cast.status_text
    model = he.ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": False})
    model.observe("tv", info, ours=False)
    snap = model.snapshot()
    assert snap["title"] == "The Iron Giant (1999)"
    assert snap["duration"] is None and not snap["can_seek"]
    assert he.playback_state.external_title_query(info) == ("film", "the iron giant", 1999, 0)
    model.observe("tv", {**info, "media_metadata": {"title": "Another Film (2020)"}}, ours=False)
    assert model.snapshot()["title"] == "Another Film (2020)"
    for status in ("Casting tab", "Casting: Chrome Mirroring", "Casting: https://private.example/secret"):
        empty = {**info, "status_text": status}
        model.observe("tv", empty, ours=False)
        assert model.snapshot()["title"] == "Title unavailable"
        assert he.playback_state.external_title_query(empty) is None


def test_mirror_explicit_top_level_media_title_is_not_discarded():
    info = {"display_name": "Chrome Mirroring", "title": "Example Film (2020)",
            "player_state": "PLAYING", "stream_type": "LIVE", "current_time": 15}
    assert he.playback_state.external_title_query(info) == ("film", "example film", 2020, 0)
    model = he.ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": False})
    model.observe("tv", info, ours=False)
    assert model.snapshot()["title"] == "Example Film (2020)"


def test_paired_sender_source_timeline_is_read_only_and_fenced_to_mirror_session():
    now = Clock()
    model = he.ExternalPlayback(clock=now, cfg=lambda: {"external_duration_lookup": False,
                                                         "external_title_duration_lookup": False})
    assert model.bind_sender() is None
    mirror = {"display_name": "Chrome Mirroring", "app_id": "mirror",
              "receiver_session_id": "session-a", "player_state": "PLAYING",
              "title": "Chrome tab casting", "current_time": 5, "stream_type": "LIVE"}
    model.observe("tv", mirror, ours=False)
    token = model.bind_sender()
    assert token
    report = {"title": "Example Film (2020)", "duration": 5400, "position": 100,
              "paused": False, "rate": 1}
    assert model.report_sender(token, 0, report)
    snap = model.snapshot()
    assert snap["title"] == "Example Film (2020)"
    assert snap["position"] == 100 and snap["duration"] == 5400
    assert snap["duration_provenance"] == "sender" and not snap["can_seek"]
    now.now += 2
    assert model.snapshot()["position"] == 102
    assert model.report_sender(token, 1, {**report, "position": 102, "paused": True})
    now.now += 2
    assert model.snapshot()["paused"] and model.snapshot()["position"] == 102
    model.observe("tv", {**mirror, "receiver_session_id": "session-b"}, ours=False)
    assert not model.report_sender(token, 2, report)
    assert model.snapshot()["duration_provenance"] == "mirroring"
    assert model.snapshot()["duration"] is None


def test_cyrano_release_metadata_disambiguates_catalogue_and_survives_sparse_status(tmp_path):
    from types import SimpleNamespace
    from media_knowledge import MediaKnowledge
    from pychromecast_backend import PyChromecastBackend

    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    for year, seconds in ((1950, 113 * 60), (1990, 137 * 60)):
        query = ("film", "cyrano de bergerac", year, 0)
        cache.put_title(query, seconds)
    for year, seconds in ((1950, 113 * 60), (1990, 137 * 60)):
        media = SimpleNamespace(player_state="PLAYING", current_time=30.0,
                                media_session_id=7, content_id="opaque", stream_type="BUFFERED",
                                media_metadata={"title": "Cyrano de Bergerac",
                                                "metadataType": 1, "releaseDate": f"{year}-01-01"})
        cast = SimpleNamespace(display_name="Default Media Receiver", app_id="A123")
        info = PyChromecastBackend._status_dict(None, media, cast)
        assert he.playback_state.external_title_query(info) == ("film", "cyrano de bergerac", year, 0)
        pending = []
        model = he.ExternalPlayback(submit=lambda work, done: pending.append((work, done)) or True)
        model.duration_cache = cache
        model.observe("tv", info, ours=False)
        sparse = {**info, "media_metadata": {"title": "Cyrano de Bergerac"}}
        model.observe("tv", sparse, ours=False)
        while pending:
            work, done = pending.pop(0)
            work()
            done()
        assert model.snapshot()["duration"] == seconds
        assert model.snapshot()["position"] >= 30
        assert not model.snapshot()["can_seek"]


def test_film_year_conflict_and_episode_airdate_do_not_authorize_wrong_runtime():
    sample = {"title": "Cyrano de Bergerac (1950)", "media_metadata": {
        "metadataType": 1, "releaseDate": "1990-01-01"}}
    assert he.playback_state.external_title_query(sample) is None
    sample = {"title": "Cyrano de Bergerac", "media_metadata": {
        "metadataType": 2, "releaseDate": "1990-01-01"}}
    assert he.playback_state.external_title_query(sample) == ("programme", "cyrano de bergerac", 0, 0)


def test_mirrored_cyrano_catalogue_runtime_never_becomes_fake_source_position(tmp_path):
    from media_knowledge import MediaKnowledge
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    cache.put_title(("film", "cyrano de bergerac", 1990, 0), 137 * 60)
    pending = []
    model = he.ExternalPlayback(submit=lambda work, done: pending.append((work, done)) or True)
    model.duration_cache = cache
    info = {"player_state": "PLAYING", "display_name": "Chrome Mirroring",
            "stream_type": "LIVE", "current_time": 20.0, "media_metadata": {
                "title": "Cyrano de Bergerac", "metadataType": 1, "releaseDate": "1990"}}
    model.observe("tv", info, ours=False)
    while pending:
        work, done = pending.pop(0)
        work()
        done()
    snap = model.snapshot()
    assert snap["duration_label"] == "2:17:00 film runtime (estimated)"
    assert snap["duration"] is None and not snap["can_seek"]
    assert snap["position"] >= 20


def test_sparse_receiver_polls_keep_the_proven_name_and_receiver_length():
    """A partial status sample must not blank Live's name/length or restart lookup.

    Real receivers (and every DLNA renderer, which reports no app or session id at
    all) drop title/``duration``/identity fields from ordinary status polls. The
    Live screen must keep the proven name and end time instead of flashing
    "Length unknown" and re-resolving a different catalogue estimate.
    """
    provider = Provider()
    model, pending, _ = _lookup_model({}, provider)
    sample = {**YOUTUBE, "media_session_id": 4}
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["duration"] == 600.0
    assert model.snapshot()["can_seek"] is True
    for sparse in (
            {k: v for k, v in sample.items()
             if k not in {"media_session_id", "duration", "supported_media_commands"}},
            {"player_state": "PLAYING", "current_time": 64.0},
            {"player_state": "PLAYING", "current_time": 67.0,
             "media_metadata": {"title": "Never Gonna Give You Up"}},
    ):
        model.observe("tv", sparse, ours=False)
        snap = model.snapshot()
        assert snap["title"] == "Never Gonna Give You Up", sparse
        assert snap["app"] == "YouTube"
        assert snap["duration"] == 600.0 and snap["duration_provenance"] == "receiver"
        # The retained end time is display-only: the sample that omitted the
        # receiver's seek evidence cannot grant seek authority by itself.
        assert snap["can_seek"] is False
    assert not pending and provider.calls == []  # no probe for a length already reported


def test_dlna_sparse_polls_keep_title_and_length_without_any_session():
    """A renderer reports no app, content or session id at all: its name must still stick."""
    model = he.ExternalPlayback(clock=Clock())
    full = {"player_state": "PLAYING", "current_time": 20.0, "duration": 3600.0,
            "title": "The Iron Giant (1999)"}
    model.observe("Bedroom TV", full, ours=False)
    assert model.snapshot()["title"] == "The Iron Giant (1999)"
    assert model.snapshot()["can_seek"] is True
    model.observe("Bedroom TV", {"player_state": "PLAYING", "current_time": 26.0}, ours=False)
    snap = model.snapshot()
    assert snap["title"] == "The Iron Giant (1999)"
    assert snap["duration"] == 3600.0 and snap["duration_provenance"] == "receiver"
    assert snap["can_seek"] is False  # display-only until the renderer repeats its evidence
    model.observe("Bedroom TV", {**full, "current_time": 32.0}, ours=False)
    assert model.snapshot()["can_seek"] is True


def test_a_real_title_with_a_slash_or_at_sign_reaches_the_live_card():
    """A music or film title is shown as reported; a location is never shown as a name."""
    model = he.ExternalPlayback(clock=Clock())
    for title in ("AC/DC Thunderstruck (1990)", "Meet @ Noon"):
        model.observe("tv", {"player_state": "PLAYING", "current_time": 3.0, "title": title},
                      ours=False)
        assert model.snapshot()["title"] == title
    hidden = he.ExternalPlayback(clock=Clock())
    hidden.observe("tv", {"player_state": "PLAYING", "current_time": 3.0,
                          "title": "https://example.com/private.mkv"}, ours=False)
    assert hidden.snapshot()["title"] is None


@pytest.mark.parametrize("reported", [3600, 3600.0, "3600"])
def test_a_reported_length_is_retained_whatever_numeric_form_the_receiver_uses(reported):
    """Display and retention must read the same receiver length, not diverge by type."""
    model = he.ExternalPlayback(clock=Clock())
    full = {"player_state": "PLAYING", "current_time": 20.0, "duration": reported,
            "title": "The Iron Giant (1999)"}
    model.observe("tv", full, ours=False)
    assert model.snapshot()["duration"] == 3600.0
    model.observe("tv", {"player_state": "PLAYING", "current_time": 26.0}, ours=False)
    assert model.snapshot()["duration"] == 3600.0
    model.observe("tv", {"player_state": "PLAYING", "current_time": 3700.0}, ours=False)
    assert model.snapshot()["duration"] is None  # past the end: the old length is stale


def test_a_conflicting_or_restarted_stream_never_inherits_the_previous_name():
    model = he.ExternalPlayback(clock=Clock())
    first = {**YOUTUBE, "title": "Old Film (2019)", "media_session_id": 4,
             "media_metadata": {"title": "Old Film (2019)"}}
    model.observe("tv", first, ours=False)
    model.observe("tv", {**first, "media_session_id": 5, "content_id": "other-stream",
                         "title": "New Film (2021)", "current_time": 2.0, "duration": None,
                         "media_metadata": {"title": "New Film (2021)"}},
                  ours=False)
    snap = model.snapshot()
    assert snap["title"] == "New Film (2021)" and snap["duration"] is None
    # A proof-less sample that jumped back to the start is a new stream, not continuity.
    model.observe("tv", first, ours=False)
    model.observe("tv", {"player_state": "PLAYING", "current_time": 0.0}, ours=False)
    snap = model.snapshot()
    assert snap["title"] is None and snap["duration"] is None


def test_youtube_app_id_proves_an_exact_public_video_without_a_display_name():
    state = he.playback_state
    assert state.external_video_identity(
        {"content_id": "dQw4w9WgXcQ", "app_id": state.YOUTUBE_APP_ID}) == "dQw4w9WgXcQ"
    assert state.external_video_identity(
        {"content_id": "dQw4w9WgXcQ", "display_name": " youtube "}) == "dQw4w9WgXcQ"
    assert state.external_video_identity(
        {"content_id": "dQw4w9WgXcQ", "display_name": "Netflix", "app_id": "APP"}) is None


def test_external_acquisition_identity_only_exposes_qualified_public_id_or_title():
    sample = {"display_name": "YouTube", "content_id": "https://www.youtube.com/watch?v=abcdefghijk",
              "title": "Example Film (2020)"}
    assert he._acquisition_identity(sample) == {
        "youtube_id": "abcdefghijk", "query": "example film (2020)"}
    assert he._acquisition_identity({"content_id": "http://private.local/token",
                                    "title": "Curb Your Enthusiasm S02E03"}) == {
        "youtube_id": None, "query": "curb your enthusiasm S02E03"}
    assert he._acquisition_identity({"display_name": "Chrome Mirroring",
                                    "title": "Chrome tab casting",
                                    "content_id": "http://private.local/token"}) == {
        "youtube_id": None, "query": None}
