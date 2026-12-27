"""The windowless core hosts the real portal over the shared room queue (#2007 step 3)."""
import http.client
import json
import os
import time
import types
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal as hp
import portal
import portal_uploads
from portal_errors import PortalRequestError


def host(**kw):
    return hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None, **kw)


def test_bind_address_is_opt_in_and_never_public():
    assert hp.bind_address({}) is None
    assert hp.bind_address({"SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_PORTAL_PORT": "5"}) == ("127.0.0.1", 5)
    assert hp.bind_address({"SMOOTHCAST_PORTAL_BIND": "192.168.1.5"}) == ("192.168.1.5", 0)
    with pytest.raises(portal.PortalError):
        hp.bind_address({"SMOOTHCAST_PORTAL_BIND": "8.8.8.8"})


def test_queue_is_the_owner_room_queue_with_revision_fencing():
    h = host()
    h.owner.handle("queue.add", {"media": "/m/a.wav"})
    h._enqueue(["/m/b.wav", "/m/a.wav"])  # duplicates are ignored by the room
    assert h.queue == ["/m/a.wav", "/m/b.wav"]
    stale = h._portal_observe_queue() - 1
    assert h._remove_queue(0, expected_revision=stale) is False
    assert h._remove_queue(0, expected_revision=h._portal_observe_queue()) is True
    assert h.queue == ["/m/b.wav"]
    assert h._remove_queue(5) is False
    assert h.clear_queue() is True and h.queue == []


def test_play_is_refused_honestly_until_a_receiver_is_attached():
    h = host()
    h._enqueue(["/m/a.wav"])
    row = h._portal_queue_status()[0]
    with pytest.raises(PortalRequestError) as err:
        h._portal_queue_action("queue_play", {"id": row["id"]})
    assert err.value.status == 409
    assert h.status()["active"] is False


def test_settings_require_the_host_session():
    h = host()
    with pytest.raises(PortalRequestError) as err:
        h._portal_handle("settings_update", {"key": "density", "value": "compact"})
    assert err.value.status == 403


def test_served_portal_logs_in_and_publishes_status_after_a_local_command():
    owner = headless_owner.HeadlessOwner()
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        def call(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
            head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                    "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
            conn.request(method, path, json.dumps(body) if body is not None else None, head)
            reply = conn.getresponse()
            data = json.loads(reply.read() or b"{}")
            return reply.status, data, reply.getheader("Set-Cookie", "")
        status, data, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
        assert status == 200
        cookie = cookie.split(";", 1)[0]
        owner.handle("queue.add", {"media": "/m/a.wav"})
        served.publish()
        status, data, _ = call("GET", "/api/status", cookie=cookie)
        assert status == 200 and data["state"]["queue_total"] == 1
    finally:
        served.close()
    assert served.host._closing is True


def test_served_portal_retention_pins_the_current_playback(tmp_path, monkeypatch):
    managers = []
    original = portal_uploads.UploadManager

    def isolated_manager(*, active_playback_path):
        manager = original(tmp_path, disk_usage=lambda p: None,
                           active_playback_path=active_playback_path)
        managers.append(manager)
        return manager

    monkeypatch.setattr(hp.portal_uploads, "UploadManager", isolated_manager)
    served = hp.HostedPortal(hp.HeadlessPortalHost(
        headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None),
        ("127.0.0.1", 0), "246810")
    try:
        path = tmp_path / ("J" * 32 + ".mkv")
        path.write_bytes(b"stale but playing")
        old = time.time() - 20 * 24 * 3600
        os.utime(path, (old, old))
        room = served.host.owner.room
        assert room.command({"kind": "claim", "key": "c1", "owner": "core"})["ok"]
        assert room.command({"kind": "play", "key": "p1", "owner": "core", "item": str(path)})["ok"]
        assert served.host.now_playing == str(path)
        managers[0].sweep_stale(force=True)
        assert path.exists()

        assert room.command({"kind": "stop", "key": "s1", "owner": "core"})["ok"]
        assert served.host.now_playing is None
        managers[0].sweep_stale(force=True)
        assert not path.exists()
    finally:
        served.close()


def test_status_names_the_up_next_row_that_is_playing(tmp_path):
    """The daemon publishes which Up Next row plays, so the room marks it instead of offering a restart (#324)."""
    from cast_portal_queue import playing_queue_id
    from test_headless_owner import FakeReceiver

    h = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(port=FakeReceiver()), cfg={},
                              save=lambda cfg: None)
    a, b_path = str(tmp_path / "a.wav"), str(tmp_path / "b.wav")
    h._enqueue([a, b_path])
    assert h.status()["queue_playing_id"] is None, "nothing plays yet"
    rows = h._portal_queue_status()
    h._portal_queue_action("queue_play", {"id": rows[1]["id"]})
    assert h.status()["queue_playing_id"] == rows[1]["id"] == playing_queue_id(h.queue, b_path)
    h._portal_handle("stop", {})
    assert h.status()["queue_playing_id"] is None, "a stopped item is not playing"
    assert playing_queue_id([a], str(tmp_path / "elsewhere.wav")) is None


def test_play_now_on_the_current_item_is_idempotent_and_keeps_its_position(tmp_path):
    """A double tap or an old page must not restart what is playing (#324)."""
    from cast_portal_queue import ALREADY_PLAYING
    from test_headless_owner import FakeReceiver

    receiver = FakeReceiver()
    owner = headless_owner.HeadlessOwner(port=receiver)
    h = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    a, b_path = str(tmp_path / "a.wav"), str(tmp_path / "b.wav")
    h._enqueue([a, b_path])
    b = h._portal_queue_status()[1]["id"]
    h._portal_queue_action("queue_play", {"id": b})
    assert owner.handle("seek", {"position": 50.0})["accepted"]
    calls, playback = list(receiver.calls), owner.room.snapshot()["playback"]

    assert h._portal_queue_action("queue_play", {"id": b}) == ALREADY_PLAYING
    assert receiver.calls == calls, "nothing is sent to the receiver: no reload, no seek to 0:00"
    assert owner.room.snapshot()["playback"] == playback
    loads = [call for call in calls if call[0] == "load"]
    assert h.now_playing == b_path

    h._portal_handle("stop", {})
    h._portal_queue_action("queue_play", {"id": b})
    assert len([call for call in receiver.calls if call[0] == "load"]) == len(loads) + 1, \
        "a stopped item plays again from the start"


def test_served_portal_offers_and_runs_one_click_recovery_after_a_refused_load():
    """#3579 / #3062: a refused LOAD under the daemon shows cast_recovery, and the room
    page's ``recover`` command retries through the owner once (409 when stale)."""
    class TV:
        name, host, ok, loads = "fake-tv", "127.0.0.1", False, []

        def load(self, media):
            self.loads.append(media)
            return self.ok

        pause = resume = stop = lambda self, *a: True
        seek = set_volume = lambda self, *a: True

    tv = TV()
    owner = headless_owner.HeadlessOwner(port=tv)
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        csrf = {}

        def call(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
            head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                    "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {}),
                    **csrf}
            conn.request(method, path, json.dumps(body) if body is not None else None, head)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")

        status, login, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
        assert status == 200
        csrf["X-CSRF-Token"] = login["csrf"]
        cookie = cookie.split(";", 1)[0]
        assert not owner.handle("play", {"media": "/m/a.wav"})["accepted"]
        served.publish()
        _, data, _ = call("GET", "/api/status", cookie=cookie)
        state = data["state"]
        offer = state["cast_recovery"]
        assert offer["kind"] == "retry" and offer["label"] == "Try again" and state["last_error"]

        def recover(token, command_id):
            _, data, _ = call("GET", "/api/status", cookie=cookie)
            return call("POST", "/api/action", {
                "client_id": "phone", "command_id": command_id, "action": "recover",
                "expected_session_id": data["state"]["session_id"],
                "expected_revision": data["state"]["revision"],
                "payload": {"token": token}}, cookie=cookie)[:2]

        tv.ok = True
        status, reply = recover(offer["token"], "r1")
        assert status == 202 and reply["ok"], reply
        assert tv.loads == ["/m/a.wav", "/m/a.wav"]
        _, data, _ = call("GET", "/api/status", cookie=cookie)
        assert data["state"]["active"] is True and data["state"]["cast_recovery"] is None
        status, reply = recover(offer["token"], "r2")  # one click, one attempt
        assert status == 409 and tv.loads == ["/m/a.wav", "/m/a.wav"], reply
    finally:
        served.close()


def test_status_read_right_after_an_accepted_command_carries_the_new_fence():
    """#3756 / #2354: an accepted command rotates the playback fence; the next status read must
    carry that fence. A guest's Seek used right after Pause/Resume was refused 409 ("Playback
    changed before your command") because the published status still held the pre-command one."""
    class TV:
        name, host = "fake-tv", "127.0.0.1"
        load = pause = resume = stop = seek = set_volume = lambda self, *a: True

    owner = headless_owner.HeadlessOwner(port=TV())
    served = hp.HostedPortal(hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        csrf = {}

        def call(method, path, body=None, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
            head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                    "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {}),
                    **csrf}
            conn.request(method, path, json.dumps(body) if body is not None else None, head)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")

        _, login, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
        csrf["X-CSRF-Token"] = login["csrf"]
        cookie = cookie.split(";", 1)[0]
        assert owner.handle("play", {"media": "/m/a.wav"})["accepted"]
        served.publish()
        for number in range(3):  # back to back, each against the fence the last receipt returned
            _, data, _ = call("GET", "/api/status", cookie=cookie)
            state = data["state"]
            status, reply, _ = call("POST", "/api/action", {
                "client_id": "phone", "command_id": f"c{number}", "action": "play_pause",
                "expected_session_id": state["session_id"], "expected_revision": state["revision"],
                "payload": {}}, cookie=cookie)
            assert status == 202, reply
            _, data, _ = call("GET", "/api/status", cookie=cookie)
            assert (data["state"]["session_id"], data["state"]["revision"]) == (reply["session_id"], reply["revision"])
    finally:
        served.close()


def test_status_says_starting_until_the_receiver_load_settles():
    """An accepted play must not read 'Playing' while the TV has nothing yet (never fake readiness)."""
    from test_headless_owner import FakeReceiver

    work = []
    owner = headless_owner.HeadlessOwner(port=FakeReceiver(), spawn=work.append)
    h = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    h._enqueue(["/m/a.wav"])
    h._portal_queue_action("queue_play", {"id": h._portal_queue_status()[0]["id"]})
    starting = h.status()
    assert work, "the LOAD is queued on a worker"
    assert starting["active"] is True and starting["state"] == "BUFFERING"
    assert starting["state_label"] == "Starting on fake-tv…"
    work.pop()()  # the receiver accepted the LOAD
    settled = h.status()
    assert settled["state"] == "PLAYING" and settled["state_label"] == "Playing"


def test_status_says_why_the_loaded_source_has_no_meter():
    path, why = "/m/a.wav", "No level meter here."
    h = host()
    h.owner.attach(SimpleNamespace(name="TV", load=lambda *_: True,
                                   levels_note=lambda item: why if item == path else None))
    h._enqueue([path])
    assert h.status()["levels_note"] is None  # nothing is playing yet
    assert h.owner.handle("play", {"media": path})["accepted"]
    status = h.status()
    assert status["levels_note"] == why and status["levels"] is None


def test_headless_status_publishes_and_revokes_real_preview_capabilities(tmp_path):
    from types import SimpleNamespace
    import portal_cover
    import portal_preview
    import streamer

    h = host()
    path = tmp_path / "Film.2001.mkv"
    info = streamer.MediaInfo(path=path, duration=90.0, vcodec="h264", video_stream_index=2)
    work = []
    preview = portal_preview.PreviewBridge(work.append)
    cover = portal_cover.CoverBridge(work.append)
    h._portal = SimpleNamespace(server=SimpleNamespace(preview_bridge=preview, cover_bridge=cover))
    selected = [("1", info)]
    h.owner.preview_media = lambda item: selected[0] if item == str(path) else None
    def publish(item):
        doc = dict(duration=90.0, state="PLAYING", busy=False, can_seek=True)
        h._publish_preview(doc, item)
        return doc
    first = publish(str(path))
    assert first["can_preview"] and preview.current(first["preview_id"])
    assert first["cover_title"] == "Film" and first["cover_year"] == 2001
    assert cover.current(first["cover_id"])
    assert len(work) == 1  # only artwork; no decoder on status
    assert publish(str(path)) == first and len(work) == 1
    selected[0] = ("2", info)
    second = publish(str(path))
    assert second["preview_id"] != first["preview_id"]
    assert not preview.current(first["preview_id"])
    idle = publish(None)
    assert not idle["can_preview"] and idle["cover_id"] is None
    assert not preview.current(second["preview_id"])


def test_owned_live_status_preserves_original_upload_title_and_source_clock(monkeypatch):
    import headless_position
    from types import SimpleNamespace

    now = [100.0]
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: now[0])
    path = "/uploads/gkva5cCF18DLhigVn8TVSJGq9IRBSqbN.mp4"
    clock = headless_position.StreamClock()
    clock.start(30, 4538, 1.5)
    h = host()
    port = SimpleNamespace(name="TV", load=lambda *_: True,
                           duration_for=lambda _: 4538,
                           playback_display=lambda item: clock.display() if item == path else None)
    h.owner.attach(port)
    h._portal_note_display_name(path, "The Iron Giant (1999).mp4")
    h._enqueue([path])
    assert h.owner.handle("play", {"media": path})["accepted"]
    assert "Iron Giant" in h.status()["title"]
    assert "gkva5" not in h.status()["title"]
    assert h.status()["position"] == 30
    now[0] += 2
    h._publish_portal_status()
    snap = h._portal_status.read()
    assert snap["position"] == pytest.approx(33)
    assert snap["duration"] == 4538 and snap["rate"] == 1.5
    now[0] += 2
    h._publish_portal_status()
    assert h._portal_status.read()["position"] == pytest.approx(36)
    clock.observe({"player_state": "BUFFERING", "current_time": 4}, True)
    h._publish_portal_status()
    assert h._portal_status.read()["state"] == "BUFFERING"
    now[0] += 5
    assert h.status()["position"] == pytest.approx(36)
    clock.transport("PLAYING", 120)
    now[0] += 2
    assert h.status()["position"] == pytest.approx(123)
    clock.transport("PAUSED")
    now[0] += 3
    assert h.status()["position"] == pytest.approx(123)
    assert h.status()["state"] == "PAUSED"


def test_a_transport_press_during_a_slow_start_is_refused_in_words_not_stalled():
    """#5502: the page gets a plain answer inside its own wait, and nothing reaches the TV."""
    import headless_portal_transport as transport
    from portal_errors import PortalRequestError
    from test_headless_owner import FakeReceiver
    budgets = []

    class Starting(FakeReceiver):
        def wait_loaded(self, timeout=60.0):
            budgets.append(timeout)
            return False

    receiver = Starting()
    owner = headless_owner.HeadlessOwner(port=receiver)
    h = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"]
    calls = list(receiver.calls)
    for operation, payload in (("stop", {}), ("seek", {"value": 30}), ("volume", {"value": 40})):
        with pytest.raises(PortalRequestError) as refused:
            h._transport(operation, payload)
        assert refused.value.status == 409 and refused.value.code == "cast.still_starting"
        assert refused.value.message == transport.STILL_STARTING
    assert receiver.calls == calls
    assert budgets and max(budgets) <= transport.OWNER_LOAD_WAIT < 4


def test_a_publish_with_no_page_open_ends_the_transcript_of_a_stopped_film():
    stopped = []
    engine = types.SimpleNamespace(item="/a.mkv", stop=lambda **kw: stopped.append(kw),
                                   names=lambda cast: {})
    owner = headless_owner.HeadlessOwner()
    served = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    served._speech = engine
    with owner._lock:  # a publish from inside an owner change must not deadlock or judge
        served._publish_portal_status()
    assert stopped == []
    served._publish_portal_status()
    assert stopped == [{"discard": True}]


def test_queue_row_shows_the_length_now_playing_shows(tmp_path):
    """A queued upload with no probed length must not read "Unknown" once the TV reports one."""
    from test_headless_owner import FakeReceiver

    port = FakeReceiver()
    port.duration_for = lambda _media: 600.0
    h = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(port=port), cfg={}, save=lambda cfg: None)
    h._enqueue([str(tmp_path / "a.wav")])
    h._portal_queue_action("queue_play", {"id": h._portal_queue_status()[0]["id"]})
    status = h.status()
    assert status["duration"] == 600.0 == status["queue"][0]["duration"]
