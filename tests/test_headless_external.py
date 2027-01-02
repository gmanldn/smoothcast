"""The headless daemon sees and controls another app's cast (#3920).

Regressed in the GTK cutover 9843da856, which deleted the desktop's external
observation with no daemon replacement. Fakes only: no receiver, no LAN.
"""
from __future__ import annotations

import js_slice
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


def test_display_clock_is_smooth_while_playing_and_frozen_when_paused():
    now = [1000.0]
    model = he.ExternalPlayback(clock=lambda: now[0])
    model.observe("tv", YOUTUBE, ours=False)
    now[0] += 2.5
    assert model.snapshot()["position"] == pytest.approx(63.5)
    model.observe("tv", {**YOUTUBE, "player_state": "PAUSED", "current_time": 70.0}, ours=False)
    now[0] += 10
    assert model.snapshot()["position"] == pytest.approx(70.0)


def test_a_repeated_cached_sample_keeps_the_running_clock():
    now = [1000.0]
    model = he.ExternalPlayback(clock=lambda: now[0])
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


def test_late_receiver_duration_does_not_rewind_cached_position():
    now = [1000.0]
    model = he.ExternalPlayback(clock=lambda: now[0])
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


@pytest.mark.parametrize("field,old,new", [("media_session_id", 1, 2),
                                           ("receiver_session_id", "app-a", "app-b")])
def test_external_new_session_reanchors_even_with_same_position(monkeypatch, field, old, new):
    now = [1000.0]
    model = he.ExternalPlayback(clock=lambda: now[0])
    sample = {**YOUTUBE, "media_session_id": 1, field: old}
    model.observe("tv", sample, ours=False)
    prior_key = model.media_key()
    now[0] += 4
    model.observe("tv", {**sample, field: new}, ours=False)
    assert model.media_key() != prior_key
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


def _lookup_model(cfg, provider, *, clock=None):
    published = []
    model = he.ExternalPlayback(cfg=lambda: cfg, provider=lambda: provider, clock=clock if clock is not None else Clock(),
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
    assert launched == commands == []  # startup observation sends no app or transport commands
    assert port.audio()["volume"] == 40
    assert port.control_external("pause") and port.control_external("seek", 12.5)
    assert port.control_external("resume") and port.control_external("stop")
    assert not port.control_external("seek", float("nan"))
    assert port.control_external("volume", 0.3) and port.control_external("mute", True)
    assert commands == [("pause",), ("seek", "12.5"), ("play",), ("stop",), ("volume", "30"),
                        ("volumemute", "true")]
    assert launched == [] and routed == []  # an observer never takes process-wide routing
    # Attaching our own receiver takes process-wide routing; the media app is
    # launched by the LOAD helper, never by an attach (#4609).
    before_cleanup = list(commands)
    port._connect()
    port._connect()
    assert launched == [] and routed == ["backend", "helper"]
    assert commands == before_cleanup
    port.close_idle()
    assert launched == [] and commands == before_cleanup

    down = cast_receiver_port.CastReceiverPort("192.168.1.21:8009", backend_factory=lambda d: backend)
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host",
                        lambda *_a, **_k: (_ for _ in ()).throw(OSError("unreachable")))
    assert down.external_info(now=10.0) is None
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host", from_host)
    assert down.external_info(now=11.0) is None  # backing off: not dialled again
    assert down.external_info(now=10.0 + cast_receiver_port.ATTACH_RETRY) is not None


def test_cast_port_sets_volume_and_mute_before_the_first_cast_over_its_own_connection(monkeypatch):
    """#9539: nothing has routed the engine to this TV yet, so level and mute use the port's backend."""
    import castctl
    import pychromecast
    launched, routed, shared, own = [], [], [], []
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host",
                        lambda *_a, **_k: SimpleNamespace(wait=lambda timeout: None, start_app=launched.append))
    monkeypatch.setattr(castctl, "set_backend", lambda backend: routed.append("backend"))
    monkeypatch.setattr(castctl, "set_cast_helper", lambda builder: routed.append("helper"))
    # The unrouted engine does not know the placeholder name.
    monkeypatch.setattr(castctl, "command", lambda device, *args, **_k: shared.append(args) or (False, "not found"))
    backend = SimpleNamespace(
        scan=lambda timeout=0: [SimpleNamespace(name="Lounge TV")], close=lambda: None,
        info=lambda device, timeout=8: dict(YOUTUBE),
        command=lambda device, *args, **_k: own.append((device, *args)) or (True, ""))
    port = cast_receiver_port.CastReceiverPort("192.168.1.20:8009", backend_factory=lambda d: backend)
    assert port.external_info()
    assert port.set_volume(0.22) and port.set_muted(True)
    assert own == [("Lounge TV", "volume", "22"), ("Lounge TV", "volumemute", "true")]
    assert port.audio() == {"volume": 22, "muted": True}
    backend.info = lambda device, timeout=8: {**YOUTUBE, "volume_level": 0.22, "volume_muted": False}  # unmuted at the TV
    assert port.refresh_audio()["muted"] is False  # a toggle reads our own connection
    assert port.set_muted(True) and own.pop() == ("Lounge TV", "volumemute", "true")
    assert shared == [] and routed == [] and launched == []
    # Transport commands stay on the engine route: they never reach another sender's playback.
    assert not port.pause() and not port.resume()
    assert shared == [("pause",), ("play",)] and len(own) == 2
    backend.command = lambda *_a, **_k: (_ for _ in ()).throw(OSError("gone"))
    assert not port.set_volume(0.5) and port.audio()["volume"] == 22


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
    assert "YouTube is playing this on the TV" in status["levels_note"]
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


def test_external_buffering_and_rate_are_preserved():
    now = [1000.0]
    model = he.ExternalPlayback(clock=lambda: now[0])
    model.observe("tv", {**YOUTUBE, "playback_rate": 2.0}, ours=False)
    now[0] += 3
    assert model.snapshot()["position"] == pytest.approx(67.0)
    assert model.snapshot()["rate"] == 2.0
    model.observe("tv", {**YOUTUBE, "player_state": "BUFFERING", "current_time": 67.0},
                  ours=False)
    now[0] += 5
    assert model.snapshot()["buffering"] is True
    assert model.snapshot()["position"] == pytest.approx(67.0)


def test_late_short_runtime_cannot_rewind_repeated_cached_sample():
    now = [1000.0]
    model, pending, _ = _lookup_model({}, Provider(), clock=lambda: now[0])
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


@pytest.mark.parametrize("warm", [True, False], ids=["warm-exact-cache", "cold-disk-cache"])
def test_mirroring_never_invents_a_source_timeline(tmp_path, warm):
    from media_knowledge import MediaKnowledge, identity_key

    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    cache.put(identity_key(query=("film", "deadpool", 2016, 0)), 6480)
    pending, published = [], []
    model = he.ExternalPlayback(
        submit=lambda work, done: pending.append((work, done)) or True,
        on_change=lambda: published.append(model.snapshot()))
    model.duration_cache = cache if warm else MediaKnowledge(cache.path)
    sample = {"player_state": "PLAYING", "title": "Chrome tab casting",
              "display_name": "Chrome Mirroring", "stream_type": "LIVE",
              "current_time": 50.0}
    port = FakePort(info=sample)
    watch = he.ExternalWatch(model, lambda: port, lambda: False,
                             lambda: published.append(model.snapshot()))
    assert watch.tick()
    snap = model.snapshot()
    assert snap["duration"] is None and snap["duration_label"] == "Tab mirroring"
    assert not pending and not snap["can_seek"]
    port.info = {**sample, "media_metadata": {"title": "Deadpool (2016)"}}
    assert watch.tick()
    label = "1:48:00 film runtime (estimated)"
    assert published[-1]["duration_label"] == (label if warm else "Tab mirroring")
    before = len(published)
    assert pending  # the worker can refine local/provider evidence
    while pending:
        work, done = pending.pop(0)
        work()
        done()
    snap = model.snapshot()
    assert snap["title"] == "Deadpool (2016)"
    assert snap["duration_label"] == label
    assert snap["duration"] is None and not snap["can_seek"]
    assert snap["position"] >= 50
    assert published[-1]["duration_label"] == label
    # Warm exact evidence has already been published by tick; cold disk
    # evidence must push the late result without waiting for another read.
    assert len(published) == before + (0 if warm else 1)
    port.info = sample
    assert watch.tick()
    assert published[-1]["duration_label"] == "Tab mirroring"


@pytest.mark.parametrize("mirroring", [True, False], ids=["mirror", "content-less"])
def test_source_switch_within_transport_rearms_bounded_fast_observation(mirroring):
    sample = {"player_state": "PLAYING", "title": "Heat (1995)", "current_time": 10.0,
              "display_name": "Chrome Mirroring" if mirroring else "Default Media Receiver",
              "media_session_id": 7, "content_id": "mirror-transport" if mirroring else None}
    model = he.ExternalPlayback(clock=Clock())
    port = FakePort(info=sample)
    published = []
    watch = he.ExternalWatch(model, lambda: port, lambda: False,
                             lambda: published.append(model.snapshot()))
    assert watch.tick()
    assert all(watch.next_interval() == he.NEW_MEDIA_INTERVAL for _ in range(he.NEW_MEDIA_READS))
    assert watch.next_interval() == he.ACTIVE_INTERVAL
    # Repeated samples and moving playhead must not indefinitely restart the burst.
    port.info = {**sample, "current_time": 11.0}
    assert watch.tick()
    assert watch.next_interval() == he.ACTIVE_INTERVAL
    port.info = {**sample, "title": "Deadpool (2016)", "current_time": 11.0}
    assert watch.tick()
    assert published[-1]["title"] == "Deadpool (2016)"
    assert watch.next_interval() == he.NEW_MEDIA_INTERVAL
    assert not port.sent and not port.loaded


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


def test_measured_external_length_survives_sparse_session_status_without_lookup():
    model = he.ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": False})
    first = {"player_state": "PLAYING", "current_time": 20.0, "duration": 5400,
             "title": "Example Film (2020)", "stream_type": "BUFFERED",
             "app_id": "app", "media_session_id": 1, "content_id": "opaque"}
    model.observe("tv", first, ours=False)
    sparse = {**first, "current_time": 25.0, "duration": None}
    model.observe("tv", sparse, ours=False)
    snap = model.snapshot()
    assert snap["duration"] == 5400 and snap["duration_provenance"] == "receiver"
    assert snap["position"] >= 25
    model.observe("tv", {**sparse, "current_time": 30.0}, ours=False)
    assert model.snapshot()["duration"] == 5400
    model.observe("tv", {**sparse, "duration": 5401}, ours=False)
    assert model.snapshot()["duration"] == 5401


@pytest.mark.parametrize("changes", [
    {"duration": 0}, {"duration": -1}, {"stream_type": "LIVE"},
    {"media_session_id": 2}, {"app_id": "other"}, {"content_id": "new"},
    {"title": "Different Film (2021)"}, {"current_time": 5500},
])
def test_sparse_runtime_never_crosses_media_or_explicit_receiver_evidence(changes):
    model = he.ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": False})
    first = {"player_state": "PLAYING", "current_time": 20.0, "duration": 5400,
             "title": "Example Film (2020)", "stream_type": "BUFFERED",
             "app_id": "app", "media_session_id": 1, "content_id": "opaque"}
    model.observe("tv", first, ours=False)
    model.observe("tv", {**first, "duration": None, **changes}, ours=False)
    assert model.snapshot()["duration"] is None


def test_passive_swarm_harvests_secondary_receivers_without_switching_live(tmp_path):
    from media_knowledge import MediaKnowledge

    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    clock, jobs = Clock(), []
    model = he.ExternalPlayback(clock=clock, submit=lambda work, done: jobs.append((work, done)) or True)
    model.duration_cache = cache
    devices = [SimpleNamespace(host=f"192.0.2.{n}", port=8009, name=f"TV {n}") for n in (1, 2, 3)]
    keys = [f"{d.host}:8009" for d in devices]
    ports = {}
    for n, key in enumerate(keys, 1):
        ports[key] = Observer(key, {"player_state": "PLAYING", "title": f"Example {n} (2020)",
                                   "duration": 600 + n, "stream_type": "BUFFERED",
                                   "current_time": 12, "content_id": f"opaque-{n}"})
    bound, ours = [None], [False]
    watch = he.ExternalWatch(model, lambda: bound[0], lambda: ours[0], lambda: None,
                            discovered=lambda: (devices, []),
                            observer=lambda kind, device: ports[f"{device.host}:8009"])

    def drain():
        while jobs:
            work, done = jobs.pop(0)
            work()
            done()

    try:
        watch.tick()
        assert model.receiver() == keys[0]
        # foreground persistence, one secondary read, and the foreground's cached-metadata lookup
        # (a receiver-reported length is still looked up to enrich metadata since #4173)
        assert len(jobs) == 3
        watch.tick()
        assert len(jobs) == 3  # no competing secondary read
        drain()
        clock.now += he.ACTIVE_INTERVAL + 0.01
        watch.tick()
        drain()
        assert model.receiver() == keys[0] and model.snapshot()["duration"] == 601
        reopened = MediaKnowledge(cache.path)
        for n in (1, 2, 3):
            assert reopened.title_duration(("film", f"example {n}", 2020, 0)) == 600 + n

        # Our selected receiver is not duplicated by the passive observers.
        bound[0], ours[0] = ports[keys[0]], True
        ports[keys[1]].info = {**ports[keys[1]].info, "title": "New Film (2021)", "duration": 777}
        clock.now += he.ACTIVE_INTERVAL + 0.01
        watch.tick()
        drain()
        assert model.snapshot() is None
        assert watch.port_for(keys[0]) is None
        assert reopened.title_duration(("film", "new film", 2021, 0)) == 777
        assert all(not port.sent and not port.loaded for port in ports.values())
    finally:
        watch.close()
        drain()


def test_secondary_harvest_drops_queued_read_after_observer_retired(tmp_path):
    from media_knowledge import MediaKnowledge
    model = he.ExternalPlayback(clock=Clock(), submit=lambda work, done: jobs.append((work, done)) or True)
    jobs = []
    model.duration_cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    port = Observer("192.0.2.2:8009", {"player_state": "PLAYING", "title": "Retired Film (2020)",
                                       "duration": 123, "stream_type": "BUFFERED"})
    watch = he.ExternalWatch(model, lambda: None, lambda: False, lambda: None)
    watch._observers[port.name] = (port, "Secondary")
    watch._sweep_knowledge(dict(watch._observers), exclude="foreground")
    assert len(jobs) == 1
    watch.close()
    work, done = jobs.pop()
    work()
    done()
    assert model.duration_cache.title_duration(("film", "retired film", 2020, 0)) is None
    assert not jobs and port.released == 1


def test_receiver_artwork_retains_later_approved_cdn_candidate():
    from pychromecast_backend import _metadata_summary
    from portal_cover_external import external_art_url

    canonical = "https://image.tmdb.org/t/p/w500/abc123.jpg"
    metadata = {"images": [
        {"url": "https://example.com/unknown.jpg"},
        {"url": "https://image.tmdb.org/t/p/original/abc123.jpg?token=private"},
        {"url": canonical},
        {"url": "https://other.example.com/private.jpg"},
        {"url": "https://image.tmdb.org.evil.example/t/p/w500/evil.jpg"},
    ]}
    summary = _metadata_summary(metadata)
    assert summary["images"] == [
        {"url": "https://example.com/unknown.jpg"}, {"url": canonical}]
    assert external_art_url({"media_metadata": summary}) == canonical

    # Do not walk arbitrarily long receiver-provided image lists.
    summary = _metadata_summary({"images": [None] * 8 + [{"url": canonical}]})
    assert "images" not in summary


@pytest.mark.parametrize("next_session", ["app-a", "app-b", None])
def test_sparse_metadata_stays_with_receiver_application_session(next_session):
    first = {"player_state": "PLAYING", "current_time": 20, "duration": 5400,
             "title": "Example Film (2020)", "stream_type": "BUFFERED",
             "app_id": "app", "media_session_id": 1, "content_id": "opaque",
             "receiver_session_id": "app-a",
             "media_metadata": {"images": [{"url": "https://image.tmdb.org/t/p/w500/example.jpg"}]}}
    sparse = {**first, "duration": None, "media_metadata": {},
              "receiver_session_id": next_session}
    result = he._continuous_metadata(first, sparse)
    if next_session == "app-a":
        assert result["duration"] == 5400
        assert result["media_metadata"]["images"] == first["media_metadata"]["images"]
    else:
        assert result == sparse
    assert sparse["duration"] is None and sparse["media_metadata"] == {}


def test_injected_clock_is_independent_of_process_monotonic(monkeypatch):
    import position_tracker

    wall = [9000.0]
    now = [100.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: wall[0])
    model = he.ExternalPlayback(clock=lambda: now[0])
    model.observe("tv", YOUTUBE, ours=False)
    wall[0] += 500
    assert model.snapshot()["position"] == pytest.approx(61.0)
    now[0] += 4
    assert model.snapshot()["position"] == pytest.approx(65.0)


# #8559: receiver app status alone is not evidence of media playback.
APP_ONLY = {"player_state": "UNKNOWN", "app_id": "1234ABCD", "display_name": "Netflix"}


@pytest.mark.parametrize("patch", [
    {"app_id": ""}, {"app_id": None}, {"display_name": "Default Media Receiver"},
    {"display_name": "Unknown application"}, {"is_stand_by": True},
    {"is_active_input": False}, {"player_state": "PLAYING"},
])
def test_app_presence_requires_recognised_receiver_evidence(patch):
    assert he.reported_app_presence({**APP_ONLY, **patch}, "TV") is None


def test_app_presence_never_acquires_media_and_expires_or_clears():
    clock = Clock()
    model = he.ExternalPlayback(clock=clock)
    assert model.observe("tv", APP_ONLY, ours=False)
    assert model.app_presence() == {"app": "Netflix", "receiver": "tv",
                                    "provenance": "receiver_app", "playback_confirmed": False}
    assert model.snapshot() is None and not model.active() and not model.playing()
    assert model.receiver() is None and model.media_key() is None
    assert not model.observe("tv", APP_ONLY, ours=False)
    clock.now += he.APP_PRESENCE_TTL
    assert model.app_presence() is None
    # Publish the removal even when the previous observation has already expired.
    assert model.observe("tv", None, ours=False)
    assert model.observe("tv", APP_ONLY, ours=False)
    assert model.observe("tv", YOUTUBE, ours=False)
    assert model.app_presence() is None and model.active()
    assert model.observe("tv", APP_ONLY, ours=True)
    assert model.app_presence() is None and not model.active()
    assert not model.observe("tv", APP_ONLY, ours=False)
    clock.now += he.OWN_GRACE + 0.01
    assert model.observe("tv", APP_ONLY, ours=False)


def test_app_presence_is_read_only_in_portal_status():
    host, port = _host(info=APP_ONLY)
    assert host.external_watch.tick()
    status = host.status()
    assert status["external"] is None and status["external_app_presence"]["app"] == "Netflix"
    assert status["levels_note"].startswith("No level meter: Netflix is open on the TV")
    assert not status["active"] and not status["can_seek"] and not status["can_play_pause"]
    assert not port.sent
    with pytest.raises(PortalRequestError):
        host._portal_handle("seek", {"value": 15})
    assert not port.sent
    port.info = {"player_state": "IDLE"}
    assert host.external_watch.tick()
    assert host.status()["external_app_presence"] is None


def test_discovered_confirmed_media_takes_precedence_over_open_app():
    kitchen = Observer("k", dict(APP_ONLY))
    lounge = Observer("l", dict(YOUTUBE))
    ports = {"192.168.1.20:8009": kitchen, "192.168.1.21:8009": lounge,
             "DLNA · Bedroom · 192.168.1.30": Observer("b", {"player_state": "IDLE"})}
    host, _ = _unconfigured_host(ports)
    assert host.external_watch.tick()
    assert host.status()["external"]["app"] == "YouTube"
    assert host.status()["external_app_presence"] is None
    lounge.info = {"player_state": "IDLE"}
    assert host.external_watch.tick()
    status = host.status()
    assert status["external"] is None
    assert status["external_app_presence"]["receiver"] == "Kitchen"
    assert not kitchen.sent and not lounge.sent


@pytest.mark.parametrize("app_id,namespaces", [
    (None, ["urn:x-cast:com.google.cast.media"]),
    ("1234ABCD", ["urn:x-cast:com.google.cast.receiver"]),
])
def test_kept_cast_mirror_drops_old_media_without_app_or_media_channel(app_id, namespaces):
    import time
    from castctl import _StatusMirror

    media = SimpleNamespace(player_state="PLAYING", duration=600.0, media_session_id=1,
                            title="Old movie", content_id="old", current_time=100.0,
                            media_metadata={"title": "Old movie"},
                            media_custom_data={"private": "old"}, supported_media_commands=3)
    receiver = SimpleNamespace(app_id=app_id, display_name="Netflix", volume_level=.5)
    cc = SimpleNamespace(wait=lambda **kwargs: None, status=receiver,
                         media_controller=SimpleNamespace(status=media),
                         socket_client=SimpleNamespace(app_namespaces=namespaces))
    status = _StatusMirror._observe(cc, time.monotonic() + 1, reused=False)
    assert status["player_state"] == "UNKNOWN"
    assert not ({"content_id", "current_time", "duration", "media_session_id", "title",
                 "media_metadata", "media_custom_data", "supported_media_commands"} & status.keys())
    assert status["display_name"] == "Netflix"


def test_app_presence_browser_message_is_honest_and_not_restored_from_cache():
    import shutil
    import subprocess
    from portal_page_js import JS

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = r"""
const assert=require("node:assert/strict");
const s={active:false,external_app_presence:{app:"Netflix",receiver:"TV",
  provenance:"receiver_app",playback_confirmed:false}};
assert.equal(externalAppPresenceText(s),"Netflix is open on TV · Playback not confirmed");
assert.equal(externalAppPresenceText({...s,active:true}),"");
assert.equal(externalAppPresenceText({...s,preparing:true}),"");
assert.equal(externalAppPresenceText({...s,external_view:true}),"");
assert.equal(externalAppPresenceText({...s,snapshot_age_ms:15000}),"");
assert.equal(externalAppPresenceText({...s,external_app_presence:{...s.external_app_presence,playback_confirmed:true}}),"");
assert.equal(externalAppPresenceText({}),"");
"""
    subprocess.run(["node", "-"], input=js_slice.functions(JS, "externalAppPresenceText")+script, text=True, check=True, timeout=10)


@pytest.mark.parametrize("old_fields,new_fields,expected_kind", [
    ({"metadataType": 1, "releaseDate": "1950"}, {"metadataType": 1, "releaseDate": "1990"}, "film"),
    ({"seriesTitle": "Example Show", "season": 1, "episode": 1},
     {"seriesTitle": "Example Show", "season": 1, "episode": 2}, "episode"),
])
def test_same_title_changed_structured_identity_never_inherits_old_metadata(
        old_fields, new_fields, expected_kind):
    first = {"player_state": "PLAYING", "current_time": 20, "duration": 5400,
             "app_id": "app", "media_session_id": 1, "content_id": "opaque",
             "receiver_session_id": "app-a",
             "media_metadata": {"title": "Example", **old_fields,
                                "images": [{"url": "https://image.tmdb.org/old.jpg"}]}}
    current = {**first, "duration": None,
               "media_metadata": {"title": "Example", **new_fields}}
    old_query = he.playback_state.external_title_query(first)
    new_query = he.playback_state.external_title_query(current)
    assert old_query[0] == new_query[0] == expected_kind
    assert old_query != new_query
    assert he._continuous_metadata(first, current) == current


def test_same_title_sparse_episode_still_inherits_known_metadata():
    first = {"player_state": "PLAYING", "current_time": 20, "duration": 1800,
             "app_id": "app", "media_session_id": 1, "content_id": "opaque",
             "receiver_session_id": "app-a",
             "media_metadata": {"title": "Example", "seriesTitle": "Example Show",
                                "season": 1, "episode": 1,
                                "images": [{"url": "https://image.tmdb.org/old.jpg"}]}}
    current = {**first, "duration": None, "media_metadata": {"title": "Example"}}
    assert he.playback_state.external_title_query(first)[0] == "episode"
    assert he.playback_state.external_title_query(current)[0] == "programme"
    result = he._continuous_metadata(first, current)
    assert result["duration"] == 1800
    assert result["media_metadata"] == first["media_metadata"]
    assert current["duration"] is None


@pytest.mark.parametrize("old_fields,partial_fields", [
    ({"seriesTitle": "Example Show", "season": 1, "episode": 1}, {"episode": 2}),
    ({"seriesTitle": "Example Show", "season": 1, "episode": 1}, {"episodeNumber": 2}),
    ({"seriesTitle": "Example Show", "season": 1, "episode": 1}, {"episode": None}),
    ({"seriesTitle": "Example Show", "season": 1, "episode": 1}, {"series_title": "Another Show"}),
    ({"metadataType": 1, "releaseDate": "1950"}, {"releaseDate": "1990"}),
])
def test_partial_identity_change_does_not_inherit_stale_metadata(old_fields, partial_fields):
    first = {"player_state": "PLAYING", "current_time": 20, "duration": 1800,
             "app_id": "app", "media_session_id": 1, "content_id": "opaque",
             "receiver_session_id": "app-a",
             "media_metadata": {"title": "Example", **old_fields,
                                "images": [{"url": "https://image.tmdb.org/old.jpg"}]}}
    current = {**first, "duration": None,
               "media_metadata": {"title": "Example", **partial_fields}}
    assert he._continuous_metadata(first, current) == current


def test_equivalent_partial_alias_retains_metadata_without_shadowing():
    first = {"player_state": "PLAYING", "current_time": 20, "duration": 1800,
             "app_id": "app", "media_session_id": 1, "content_id": "opaque",
             "receiver_session_id": "app-a",
             "media_metadata": {"title": "Example", "seriesTitle": "Example Show",
                                "season": 1, "episode": 1,
                                "images": [{"url": "https://image.tmdb.org/old.jpg"}]}}
    current = {**first, "duration": None,
               "media_metadata": {"title": "Example", "episodeNumber": "01"}}
    result = he._continuous_metadata(first, current)
    assert result["duration"] == 1800
    assert result["media_metadata"]["images"] == first["media_metadata"]["images"]
    assert "episode" not in result["media_metadata"]
    assert result["media_metadata"]["episodeNumber"] == "01"
    assert he.playback_state.external_title_query(result) == he.playback_state.external_title_query(first)


@pytest.mark.parametrize("warm", [True, False])
def test_paired_sender_public_catalogue_uses_receiver_durable_cache(tmp_path, monkeypatch, warm):
    import link_acquisition
    from external_metadata_cache import MetadataCache
    from media_knowledge import MediaKnowledge

    path = tmp_path / "external.sqlite3"
    query = ("film", "example film", 2020, 0)
    record = {"kind": "film", "title": "Example Film", "year": 2020,
              "provider": "Apple", "provider_id": 801, "confidence": 0.99,
              "match_basis": "exact_title_year_unique", "runtime": 5400,
              "description": "Catalogue description."}
    if warm:
        assert MetadataCache(path).put(query, record)
    calls = []

    def lookup(q, cancelled, *, provider=None):
        calls.append(q)
        return record

    monkeypatch.setattr(link_acquisition, "catalogue_title_metadata", lookup)
    jobs = []

    def submit(work, *, done):
        jobs.append((work, done))
        return True

    model = he.ExternalPlayback(clock=Clock(), submit=submit,
                                cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": True})
    model.duration_cache = MediaKnowledge(path)
    mirror = {"display_name": "Chrome Mirroring", "app_id": "mirror",
              "receiver_session_id": "session-a", "player_state": "PLAYING",
              "title": "Chrome tab casting", "current_time": 5, "stream_type": "LIVE"}
    model.observe("tv", mirror, ours=False)
    token = model.bind_sender()
    assert token
    assert model.report_sender(token, 0, {"title": "Example Film (2020)", "duration": 5400,
                                          "position": 100, "paused": False, "rate": 1})
    while jobs:
        work, done = jobs.pop(0)
        work()
        done()
    assert model.snapshot()["rich_metadata"]["description"] == "Catalogue description."
    assert MetadataCache(path).get(query)["runtime"] == 5400
    assert calls == ([] if warm else [query])
    assert model._public_metadata_cache() is model._metadata_cache


def test_catalogue_length_cannot_freeze_the_running_external_playhead():
    now = [1000.0]
    model, pending, _ = _lookup_model({}, Provider(), clock=lambda: now[0])
    sample = {k: v for k, v in YOUTUBE.items() if k != "duration"}
    model.observe("tv", sample, ours=False)
    work, done = pending.pop()
    work()
    done()
    assert model.snapshot()["duration"] == 212.0
    assert not model.snapshot()["can_seek"]
    now[0] += 160
    snap = model.snapshot()
    assert snap["position"] == pytest.approx(221.0)
    assert snap["duration"] is None and snap["duration_provenance"] == "unknown"
    assert snap["duration_label"] == "Length unknown"
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["position"] == pytest.approx(221.0)
    assert model.snapshot()["duration"] is None
    model.observe("tv", {**sample, "duration": 600.0}, ours=False)
    assert model.snapshot()["duration"] == 600.0
    assert model.snapshot()["position"] == pytest.approx(221.0)
    model.observe("tv", {**sample, "duration": 600.0, "current_time": 0.0}, ours=False)
    assert model.snapshot()["position"] == pytest.approx(0.0)


def test_initial_runtime_hint_never_caps_receiver_clock():
    now = [1000.0]
    model = he.ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": False},
                                clock=lambda: now[0])
    sample = {"player_state": "PLAYING", "current_time": 50.0,
              "title": "Example Film (runtime: 1 min)", "display_name": "Default Media Receiver"}
    model.observe("tv", sample, ours=False)
    assert model.snapshot()["duration"] == 60.0
    now[0] += 15
    assert model.snapshot()["position"] == pytest.approx(65.0)
    assert model.snapshot()["duration"] is None
    model.observe("tv", {**sample, "player_state": "PAUSED", "current_time": 65.0}, ours=False)
    now[0] += 20
    assert model.snapshot()["position"] == pytest.approx(65.0)


def test_paired_sender_refreshes_sparse_catalogue_without_hiding_valid_metadata(tmp_path, monkeypatch):
    import link_acquisition
    from external_metadata_cache import MetadataCache, _SPARSE_RECHECK
    from media_knowledge import MediaKnowledge

    clock = Clock()
    wall = lambda: 1_800_000_000 + clock.now
    path = tmp_path / "external.sqlite3"
    query = ("film", "example film", 2020, 0)
    record = {"kind": "film", "title": "Example Film", "year": 2020,
              "provider": "Apple", "provider_id": 801, "confidence": 0.99,
              "match_basis": "exact_title_year_unique", "runtime": 5400,
              "description": None, "genres": []}
    cache = MetadataCache(path, clock=wall)
    assert cache.put(query, record)
    calls, jobs = [], []

    def lookup(q, cancelled, *, provider=None):
        calls.append(q)
        return dict(record, description="Recovered synopsis.", genres=["Drama"])

    def submit(work, *, done):
        jobs.append((work, done))
        return True

    monkeypatch.setattr(link_acquisition, "catalogue_title_metadata", lookup)
    model = he.ExternalPlayback(clock=clock, submit=submit,
                                cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": True})
    model.duration_cache = MediaKnowledge(path, clock=wall)
    model._metadata_cache = cache
    mirror = {"display_name": "Chrome Mirroring", "app_id": "mirror",
              "receiver_session_id": "session-a", "player_state": "PLAYING",
              "title": "Chrome tab casting", "current_time": 5, "stream_type": "LIVE"}
    model.observe("tv", mirror, ours=False)
    token = model.bind_sender()

    def report(sequence):
        assert model.report_sender(token, sequence, {"title": "Example Film (2020)", "duration": 5500,
                                                   "position": 100 + sequence, "paused": False, "rate": 1})

    report(0)
    while jobs:
        work, done = jobs.pop(0)
        work()
        done()
    assert model.snapshot()["rich_metadata"]["description"] is None
    assert not calls
    for sequence in range(1, int(_SPARSE_RECHECK // 5)):
        clock.now += 5
        report(sequence)
        assert not jobs
    clock.now += 5
    sequence = int(_SPARSE_RECHECK // 5)
    report(sequence)
    assert len(jobs) == 1
    pending = model.snapshot()
    assert pending["rich_metadata"]["description"] is None
    assert pending["duration"] == 5500 and pending["position"] == 100 + sequence
    work, done = jobs.pop()
    work()
    done()
    current = model.snapshot()
    assert current["rich_metadata"]["description"] == "Recovered synopsis."
    assert current["duration"] == 5500 and current["position"] == pending["position"]
    assert calls == [query]
    clock.now += 5
    report(sequence + 1)
    assert not jobs


def test_paired_sender_expired_catalogue_is_hidden_without_changing_source_clock(tmp_path, monkeypatch):
    from external_metadata_cache import MetadataCache, TTL
    from media_knowledge import MediaKnowledge

    clock = Clock()
    wall = lambda: 1_800_000_000 + clock.now
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=wall)
    query = ("film", "example film", 2020, 0)
    assert cache.put(query, {"kind": "film", "title": "Example Film", "year": 2020,
                            "provider": "Apple", "provider_id": 801, "confidence": 0.99,
                            "match_basis": "exact_title_year_unique", "runtime": 5400,
                            "description": "Synopsis.", "genres": ["Drama"]},
                     observed_at=wall() - TTL + 5)
    jobs = []

    def submit(work, *, done):
        jobs.append((work, done))
        return True

    model = he.ExternalPlayback(clock=clock, submit=submit,
                                cfg=lambda: {"external_duration_lookup": False,
                                             "external_title_duration_lookup": True})
    model.duration_cache = MediaKnowledge(path, clock=wall)
    model._metadata_cache = cache
    model.observe("tv", {"display_name": "Chrome Mirroring", "app_id": "mirror",
                        "receiver_session_id": "session-a", "player_state": "PLAYING",
                        "title": "Chrome tab casting", "stream_type": "LIVE"}, ours=False)
    token = model.bind_sender()
    assert model.report_sender(token, 0, {"title": "Example Film (2020)", "duration": 5500,
                                          "position": 100, "paused": False, "rate": 1})
    while jobs:
        work, done = jobs.pop(0)
        work()
        done()
    assert model.snapshot()["rich_metadata"]["description"] == "Synopsis."
    clock.now += 5
    current = model.snapshot()
    assert current["rich_metadata"] is None
    assert current["duration"] == 5500 and current["position"] == 105
