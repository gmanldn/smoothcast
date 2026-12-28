"""#8641: "Cast now" on a magnet queues at the top and casts when downloaded, only on a free TV."""
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal as hp
import link_acquisition as acquisition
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
    tv.active = True  # nothing casts while busy, the order still holds
    deliver("/m/two.mp4", 1)
    tv.active = False
    deliver("/m/three.mp4", 2)
    assert tv.casts == []
    deliver("/m/one.mp4", 0)
    assert host.queue == ["/m/one.mp4", "/m/two.mp4", "/m/three.mp4", "/m/waiting.mp4"]
    assert tv.casts == [str(Path("/m/one.mp4"))]  # the owner casts a Path: native separators


@pytest.mark.parametrize("change", ["playing", "external", "unreadable", "other_device", "signed_out"])
def test_busy_or_changed_tv_leaves_the_item_queued(room, change):
    host, owner, tv, deliver = room
    if change == "playing":
        assert owner.room.command({"kind": "claim", "key": "c", "owner": "core"})["ok"]
        assert owner.room.command({"kind": "play", "key": "p", "owner": "core", "item": "/m/on.mp4"})["ok"]
    elif change == "external":
        tv.active = True
    elif change == "unreadable":
        tv.has_info = False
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
    finally:
        provider.resume.set()
        rig.close()
