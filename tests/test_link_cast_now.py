"""#8641, #10638: "Cast now" on a magnet queues at the top and takes over the TV when downloaded."""
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal as hp
import headless_takeover
import link_acquisition as acquisition
import portal_room
from cast_portal_queue import portal_queue_id
from portal_errors import PortalRequestError

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40
TARGET = "f" * 64


class Provider:
    def __init__(self):
        self.resume = threading.Event()

    def capabilities(self):
        return {"youtube": True, "magnet": True}

    def acquire(self, source, root, stage, progress, cancelled):
        assert self.resume.wait(30)
        path = root / "sample.mp4"
        path.write_bytes(b"testdata")
        return path


def finish(jobs, provider):
    provider.resume.set()
    worker = jobs._worker
    if worker is not None:
        worker.join(30)


def click(rank=0, batch="b1"):
    return {"target": TARGET, "batch": batch, "rank": rank}


def test_only_a_cast_now_request_carries_intent_to_delivery(tmp_path):
    for name, cast, expected in (("plain", None, {}), ("now", click(), {"cast": {"owner": "guest", **click()}})):
        provider, delivered = Provider(), []
        jobs = acquisition.LinkJobs(tmp_path / name, provider,
                                    lambda owner, path, _sink=delivered, **extra: _sink.append(extra), lambda owner: True)
        jobs.submit("guest", MAGNET, "request", cast=cast)
        finish(jobs, provider)
        jobs.close()
        assert delivered == [expected]


def test_cast_now_joins_a_download_in_flight_under_the_clicker(tmp_path):
    provider, delivered = Provider(), []
    jobs = acquisition.LinkJobs(tmp_path, provider,
                                lambda owner, path, **extra: delivered.append((owner, extra)), lambda owner: True)
    first = jobs.submit("adder", MAGNET, "add")
    assert jobs.submit("caster", MAGNET, "cast", cast=click()) == first
    finish(jobs, provider)
    jobs.close()
    assert delivered == [("adder", {"cast": {"owner": "caster", **click()}})]


def test_a_restart_drops_the_cast_intent(tmp_path):
    provider = Provider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *a, **k: None, lambda owner: True)
    jobs.submit("guest", MAGNET, "request", cast=click())
    assert TARGET not in (tmp_path / "acquisition-journal.json").read_text()
    jobs.close()
    finish(jobs, provider)


@pytest.mark.parametrize("bad", [True, {}, click(rank=-1), {**click(), "target": "x"}])
def test_malformed_cast_requests_are_refused(tmp_path, bad):
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *a: None, lambda owner: True)
    with pytest.raises(acquisition.LinkError) as err:
        jobs.submit("guest", MAGNET, "request", cast=bad)
    assert err.value.status == 400
    jobs.close()


@pytest.fixture
def room(monkeypatch):
    owner = headless_owner.HeadlessOwner()
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    tv = SimpleNamespace(target=TARGET, active=False, has_info=True, sessions={"guest"}, casts=[])
    host._portal = SimpleNamespace(server=SimpleNamespace(session_key_active=lambda key: key in tv.sessions))
    monkeypatch.setattr(owner, "receiver_view", lambda: {"has_info": tv.has_info})
    host._portal_upload_path = lambda payload: payload["path"]
    host._portal_upload_target = lambda: {"target_id": tv.target, "active": tv.active}
    host._portal_contributor = lambda payload: None
    host._cast_path = lambda path, start: tv.casts.append(str(path))

    def deliver(path, rank=0, batch="b1"):
        host._portal_handle("queue_add", {
            "path": path, "name": path, "_portal_source": "link", "_portal_auth_key": "guest",
            "_portal_link_cast": {"owner": "guest", **click(rank, batch)}})

    return host, owner, tv, deliver


def test_free_tv_casts_the_top_item(room):
    host, _owner, tv, deliver = room
    host._enqueue(["/m/waiting.mp4"])
    deliver("/m/new.mp4")
    assert host.queue == ["/m/new.mp4", "/m/waiting.mp4"]
    assert tv.casts == [str(Path("/m/new.mp4"))]  # the owner casts a Path: native separators


def test_a_batch_keeps_selection_order_and_only_the_first_casts(room):
    host, _owner, tv, deliver = room
    host._enqueue(["/m/waiting.mp4"])
    deliver("/m/two.mp4", 1)
    deliver("/m/three.mp4", 2)
    assert tv.casts == []
    deliver("/m/one.mp4", 0)
    assert host.queue == ["/m/one.mp4", "/m/two.mp4", "/m/three.mp4", "/m/waiting.mp4"]
    assert tv.casts == [str(Path("/m/one.mp4"))]  # the owner casts a Path: native separators


@pytest.mark.parametrize("busy", ["playing", "external", "unreadable"])
def test_whatever_is_on_the_tv_is_taken_over(room, busy):
    """Owner decision (#10638): Cast now always wins, however long the download took."""
    host, owner, tv, deliver = room
    if busy == "playing":
        assert owner.room.command({"kind": "claim", "key": "c", "owner": "core"})["ok"]
        assert owner.room.command({"kind": "play", "key": "p", "owner": "core", "item": "/m/on.mp4"})["ok"]
    elif busy == "external":
        tv.active = True
    else:
        tv.has_info = False
    deliver("/m/new.mp4")
    assert tv.casts == [str(Path("/m/new.mp4"))]


@pytest.mark.parametrize("change", ["command_in_flight", "other_device", "signed_out"])
def test_busy_or_changed_tv_leaves_the_item_queued(room, change):
    """What is on the TV never refuses (above); a command in flight, a changed TV or a signed-out adder does."""
    host, _owner, tv, deliver = room
    if change == "command_in_flight":
        host.busy = True
    elif change == "other_device":
        tv.target = "0" * 64
    else:
        tv.sessions = {"other"}
    if change == "signed_out":
        with pytest.raises(PortalRequestError) as err:
            deliver("/m/new.mp4")
        assert err.value.status == 401
    else:
        deliver("/m/new.mp4")
        assert "/m/new.mp4" in host.queue
    assert tv.casts == []


class Session:
    """The portal server's session lookups over a real room roster."""

    def __init__(self, *names):
        self.room = portal_room.PortalRoom()
        self.people = {name: self.room.join(name.title()) for name in names}

    def session_key_active(self, key):
        return key in self.people

    def session_display_name(self, key):
        return self.people[key].name if key in self.people else None

    def session_key_participant(self, key):
        return self.people[key].id if key in self.people else None

    def notices(self):
        return [(event["actor"], event["data"]) for event in self.room.snapshot()["activity"]
                if event["type"] == "action"]


def deliver_for(host, path, *, adder, clicker):
    host._portal_handle("queue_add", {
        "path": path, "name": "New Film.mp4", "_portal_source": "link", "_portal_auth_key": adder,
        "_portal_link_cast": {"owner": clicker, **click()}})


def test_the_room_is_told_who_took_the_tv_and_with_what(room):
    host, _owner, tv, _deliver = room
    host._portal.server = server = Session("adder", "clicker")
    deliver_for(host, "/m/new.mp4", adder="adder", clicker="clicker")
    assert tv.casts == [str(Path("/m/new.mp4"))]
    [(actor, notice)] = server.notices()
    assert actor == server.people["clicker"].id
    assert notice == {"name": "Clicker", "action": "queue_play", "outcome": "accepted", "title": "New Film"}


def test_the_room_is_told_when_the_cast_was_refused(room):
    host, _owner, tv, _deliver = room
    host._portal.server = server = Session("guest")
    tv.target = "0" * 64
    deliver_for(host, "/m/new.mp4", adder="guest", clicker="guest")
    assert tv.casts == [] and portal_queue_id("/m/new.mp4") in {row["id"] for row in host._portal_queue_status()}
    [(_actor, notice)] = server.notices()
    assert (notice["action"], notice["outcome"], notice["reason"]) == ("queue_play", "rejected", "conflict")


def test_the_takeover_is_the_clickers_and_keeps_the_rules_between_two_people():
    """Through the real owner: the person who pressed Cast now is the caster, not the adder."""
    import cast_takeover as ct
    from test_headless_takeover import Rig

    def finished(playing_for):
        rig = Rig()
        host = hp.HeadlessPortalHost(rig.owner, cfg={}, save=lambda cfg: None)
        rig.owner.on_change = None
        host._portal = SimpleNamespace(server=Session("adder", "clicker"))
        host._portal_upload_path = lambda payload: payload["path"]
        host._portal_upload_target = lambda: {"target_id": TARGET, "active": True}
        rig.cast(headless_takeover.Caster(playing_for, playing_for.title()), "/m/on.mp4")
        assert rig.item() == "/m/on.mp4"
        deliver_for(host, "/m/new.mp4", adder="adder", clicker="clicker")
        return rig

    new = str(Path("/m/new.mp4"))
    assert finished("clicker").item() == new  # their own cast is replaced at once
    rig = finished("adder")  # someone else's cast is still starting: the clicker is next up
    assert rig.item() == "/m/on.mp4" and rig.card()["waiting"] == "Clicker"
    rig.wait(ct.STUCK_AFTER)
    assert rig.item() == new


def test_a_plain_link_delivery_never_casts(room):
    host, _owner, tv, _deliver = room
    host._portal_handle("queue_add", {"path": "/m/new.mp4", "name": "new", "_portal_source": "link",
                                      "_portal_auth_key": "guest"})
    assert host.queue == ["/m/new.mp4"] and tv.casts == []


def test_a_clicker_who_has_left_queues_without_casting(room):
    host, _owner, tv, _deliver = room
    host._portal_handle("queue_add", {
        "path": "/m/new.mp4", "name": "new", "_portal_source": "link", "_portal_auth_key": "guest",
        "_portal_link_cast": {"owner": "gone", **click()}})
    assert host.queue == ["/m/new.mp4"] and tv.casts == []


def test_room_http_carries_a_valid_cast_request_to_delivery_and_refuses_a_malformed_one(tmp_path):
    from test_portal import PortalRig, decode, login

    rig, provider, delivered = PortalRig(), Provider(), []
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda owner, path, **extra: delivered.append(extra),
                                rig.server.session_key_active)
    rig.server.link_jobs = jobs
    try:
        _status, joined, cookie = login(rig, name="Guest")
        auth = {"cookie": cookie, "csrf": joined["csrf"], "origin": "http://" + rig.host}
        body = {"url": MAGNET, "request_id": "r1", "cast_when_ready": {"target": "x", "batch": "b", "rank": 0}}
        status, _reply, _ = rig.request("POST", "/api/link-jobs", body, **auth)
        assert status == 400
        status, reply, _ = rig.request("POST", "/api/link-jobs", {**body, "cast_when_ready": click()}, **auth)
        assert status == 202 and decode(reply)["id"]
        finish(jobs, provider)
        assert delivered[0]["cast"]["target"] == TARGET and delivered[0]["cast"]["owner"]
        clicker = rig.server.session_key_participant(delivered[0]["cast"]["owner"])
        assert clicker == rig.server.session_participant(cookie.split("=", 1)[1].split(";")[0])
        assert rig.server.session_key_participant("0" * 64) is None
    finally:
        provider.resume.set()
        rig.close()
