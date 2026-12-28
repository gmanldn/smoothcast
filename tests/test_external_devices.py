"""Per-receiver rows from the receivers' own reports (#8567). Fakes only: no LAN."""
from __future__ import annotations

import http.client
import json
from types import SimpleNamespace

import pytest

import external_devices
import headless_external as he
import headless_owner
import headless_portal as hp
import portal
from media_knowledge import MediaKnowledge
from test_headless_external import APP_ONLY, YOUTUBE, Clock, FakePort, Observer, _unconfigured_host

KITCHEN, LOUNGE, BEDROOM = "192.168.1.20:8009", "192.168.1.21:8009", "DLNA · Bedroom · 192.168.1.30"


def _ports(**infos):
    idle = {"player_state": "IDLE"}
    return {KITCHEN: Observer(KITCHEN, infos.get("kitchen", dict(idle))),
            LOUNGE: Observer(LOUNGE, infos.get("lounge", dict(idle))),
            BEDROOM: Observer(BEDROOM, infos.get("bedroom", dict(idle)))}


def test_each_receiver_gets_its_own_row_without_addresses_or_controls():
    ports = _ports(kitchen=dict(APP_ONLY), bedroom={"player_state": "PAUSED", "title": "Song"})
    host, _ = _unconfigured_host(ports)
    host.external_watch.tick()
    rows = {row["receiver"]: row for row in host.status()["external_devices"]}
    assert rows["Kitchen"]["status"] == "app_open" and rows["Kitchen"]["title"] is None
    assert rows["Bedroom"]["status"] == "paused" and rows["Bedroom"]["title"] == "Song"
    assert set(rows) == {"Kitchen", "Bedroom"}  # idle receivers have no row
    assert "192.168." not in json.dumps(list(rows.values()))
    assert not any(key.startswith("can_") for row in rows.values() for key in row)
    assert not any(port.sent for port in ports.values())


def test_a_receiver_that_goes_idle_unreachable_or_undiscovered_leaves():
    ports = _ports(kitchen=dict(APP_ONLY), lounge=dict(APP_ONLY), bedroom=dict(APP_ONLY))
    host, _ = _unconfigured_host(ports)
    watch = host.external_watch
    watch.tick()
    assert len(watch.devices.snapshot()) == 3
    ports[KITCHEN].info = {"player_state": "IDLE"}
    ports[LOUNGE].info = None
    watch.tick()
    assert [row["receiver"] for row in watch.devices.snapshot()] == ["Bedroom"]
    watch._discovered = lambda: ([], [])
    watch.tick()
    assert host.status()["external_devices"] == []


def test_a_row_not_re_read_expires_and_asks_for_one_more_publication():
    clock = Clock()
    table = external_devices.ExternalDevices(clock)
    table.record(LOUNGE, "Lounge TV", dict(YOUTUBE))
    assert table.pending()
    clock.now += external_devices.TTL - 1
    assert table.snapshot()[0]["observed_age_ms"] == (external_devices.TTL - 1) * 1000
    clock.now += 1
    assert table.pending()  # the removal itself must reach the page
    assert table.snapshot() == [] and not table.pending()


def test_our_own_stream_and_address_names_are_never_shown():
    table = external_devices.ExternalDevices(Clock())
    table.record(LOUNGE, "Lounge TV", dict(YOUTUBE), own_content=YOUTUBE["content_id"])
    assert table.snapshot() == []
    table.record(LOUNGE, LOUNGE, dict(YOUTUBE))
    table.record(KITCHEN, "TV at 192.168.1.20", dict(YOUTUBE))
    table.record(BEDROOM, "TV fe80::1c2b:3d4e", dict(YOUTUBE))
    assert {row["receiver"] for row in table.snapshot()} == {external_devices.UNNAMED}
    table.record(BEDROOM, "Den: TV 2", dict(YOUTUBE))
    assert "Den: TV 2" in {row["receiver"] for row in table.snapshot()}


def test_a_bound_sample_the_model_rejects_as_our_tail_has_no_row():
    host, _ = _unconfigured_host(_ports())
    host.owner.attach(FakePort(info={"player_state": "PLAYING", "current_time": 3.0}))
    watch = host.external_watch
    watch.model._own_until = watch.model._clock() + 60  # just after our own stop: no content id
    watch.tick()
    assert watch.devices.snapshot() == []


def test_our_playback_on_the_bound_receiver_removes_its_row():
    host, _ = _unconfigured_host(_ports())
    port = FakePort()
    host.owner.attach(port)
    host.external_watch.tick()
    assert len(host.status()["external_devices"]) == 1
    host.owner.own_playback = host.external_watch._ours = lambda: True
    host.external_watch.tick()
    assert host.external_watch.devices.snapshot() == []


@pytest.mark.parametrize("is_host", [True, False])
def test_only_the_host_browser_is_sent_the_device_rows(is_host, monkeypatch):
    owner = headless_owner.HeadlessOwner()
    owner.attach(FakePort())
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        served.host.external_watch.tick()
        server = served.host._portal.server
        monkeypatch.setattr(server, "session_is_host", lambda token: is_host)
        monkeypatch.setattr(server, "session_key_is_host", lambda key: is_host)

        def call(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
            head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                    "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
            conn.request(method, path, json.dumps(body) if body is not None else None, head)
            reply = conn.getresponse()
            return json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")

        _data, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Someone"})
        data, _ = call("GET", "/api/status", cookie=cookie.split(";", 1)[0])
        assert ("external_devices" in data["state"]) is is_host
        handler = SimpleNamespace(server=server, _stream_is_host=is_host)
        before = portal._Handler._event_key(handler)
        owner.bound_port().info = {**YOUTUBE, "title": "Something else"}
        served.host.external_watch.devices.record("elsewhere", "Den", dict(YOUTUBE))
        served.host._publish_portal_status()
        fields = portal._Handler._event_key(handler)[0]
        assert (fields != before[0]) is is_host
    finally:
        served.close()


def test_receivers_beside_the_playing_one_stay_listed_through_the_secondary_sweep(tmp_path):
    """While one receiver plays, the watch loop stops at it: the others refresh by sweep."""
    clock, jobs = Clock(), []
    model = he.ExternalPlayback(clock=clock, submit=lambda work, done: jobs.append((work, done)) or True)
    model.duration_cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    devices = [SimpleNamespace(host=f"192.0.2.{n}", port=8009, name=f"TV {n}") for n in range(8)]
    ports = {f"{d.host}:8009": Observer(f"{d.host}:8009", dict(APP_ONLY)) for d in devices}
    ports["192.0.2.0:8009"].info = dict(YOUTUBE)
    watch = he.ExternalWatch(model, lambda: None, lambda: False, lambda: None,
                             discovered=lambda: (devices, []),
                             observer=lambda _kind, d: ports[f"{d.host}:8009"])

    def run(seconds):
        for _ in range(int(seconds / he.ACTIVE_INTERVAL)):
            watch.tick()
            while jobs:
                work, done = jobs.pop()
                work()
                done()
            clock.now += he.ACTIVE_INTERVAL

    run(2 * external_devices.TTL)
    assert {row["receiver"] for row in watch.devices.snapshot()} == {d.name for d in devices}
    ports["192.0.2.5:8009"].info = {"player_state": "IDLE"}
    run(he.ACTIVE_INTERVAL * 8)
    assert {row["receiver"] for row in watch.devices.snapshot()} == {d.name for d in devices} - {"TV 5"}
