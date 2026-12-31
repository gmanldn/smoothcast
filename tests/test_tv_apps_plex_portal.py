"""The host moves a home from Plex in the room page: real uploads to a real room on loopback."""
import http.client
import json
import os
import shutil
import sqlite3
import stat
import threading
import time
from collections import namedtuple
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal as hp
import plex_library_import as move
import portal
import portal_plex_move as page
import task_runtime
import tv_apps_client
import tv_apps_library
import tv_apps_lists
from plex_library_fixture import PlexFixture, home, install
from tv_apps_store import Play, Store, user_id

PIN = "246810"
TB = 1024 ** 4
Disk = namedtuple("Disk", "total used free")


class Browser:
    def __init__(self, port, name):
        self.port, self.head = port, {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"}
        status, joined, headers = self.send("/api/login", json.dumps({"pin": PIN, "name": name}))
        assert status == 200
        self.head |= {"Cookie": headers["Set-Cookie"].split(";")[0], "X-CSRF-Token": joined["csrf"]}

    def send(self, path, body, **headers):
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            link.request("POST", path, body, {**self.head, "Content-Type": "application/json",
                                              **{k.replace("_", "-"): v for k, v in headers.items()}})
            reply = link.getresponse()
            return reply.status, json.loads(reply.read()), reply.headers
        finally:
            link.close()

    def ask(self, op, **more):
        return self.send("/api/update", json.dumps({"action": "plex_move", "op": op, **more}))[:2]

    def piece(self, number, start, data, size, **more):
        return self.send("/api/update", data, **{"Content_Type": "application/octet-stream", "X_Move_Id": number,
                         "Content_Range": f"bytes {start}-{start + len(data) - 1}/{size}", **more})[:2]

    def upload(self, data, name="library.db", piece=page.PIECE):
        status, state = self.ask("start", name=name, size=len(data), modified=7)
        assert status == 200, state
        for start in range(0, len(data), piece):
            status, state = self.piece(state["id"], start, data[start:start + piece], len(data))
            if status != 200:
                return state
        return self.settled()

    def settled(self):
        """The state once nothing is being worked on."""
        ends = time.monotonic() + 20
        while time.monotonic() < ends:
            _status, state = self.ask("state")
            if state.get("step") not in ("checking", "applying", "undoing", None):
                return state
            threading.Event().wait(0.2)
        raise AssertionError(f"still working: {state}")


@pytest.fixture
def plex(tmp_path):
    return PlexFixture(tmp_path / "com.plexapp.plugins.library.db")


@pytest.fixture
def rows(plex):
    return home(plex)


@pytest.fixture
def room(tmp_path, monkeypatch, rows):
    install(monkeypatch, tmp_path, rows)
    monkeypatch.setattr(page.shutil, "disk_usage", lambda _path: Disk(TB, 0, TB))
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    served = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None),
                             ("127.0.0.1", 0), PIN)
    yield served
    served.close()
    runtime.shutdown(5)


@pytest.fixture
def host(room):
    return Browser(room.port, "Owner")


def left(tmp_path):
    """What of the uploaded file is on disk."""
    return [path for path in (tmp_path / "cache" / "plex-move").glob("run-*")]


def watched(tmp_path):
    store = Store(tmp_path / "state" / "tv-apps.sqlite3")
    try:
        return {user.name: len(store.plays(user.id)) for user in store.users()}
    finally:
        store.close()


def test_two_people_move_across_and_back(room, host, plex, tmp_path):
    data = plex.save().read_bytes()
    seen = host.upload(data, piece=len(data) // 3 + 1)
    assert seen["step"] == "ready" and not (tmp_path / "state" / "tv-apps.sqlite3").exists()
    people = {p["plex"]: (p["account"], p["house"], p["new"]) for p in seen["preview"]["people"]}
    assert people == {"Owner": ("1", "Owner", True), "Kid": ("77", "Kid", True)}
    folder, = left(tmp_path)
    if os.name == "posix":
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert stat.S_IMODE((folder / page.STAGED).stat().st_mode) == 0o600

    assert host.ask("preview", id=seen["id"], people={"77": "Sam"})[0] == 200
    seen = host.settled()                       # a page opened later sees the same move
    assert [p["house"] for p in Browser(room.port, "Owner").ask("state")[1]["preview"]["people"]] == ["Sam", "Owner"]
    assert host.ask("apply", id=seen["id"])[0] == 200
    done = host.settled()
    assert done["outcome"]["kind"] == "applied" and done["outcome"]["changed"] == done["undo"]["changed"] == 5
    assert watched(tmp_path) == {"Owner": 2, "Sam": 3} and left(tmp_path) == []
    assert "Kid -> Sam" in host.ask("list")[1]["text"]

    assert host.ask("undo")[0] == 200
    back = host.settled()
    assert back["outcome"]["restored"] == 5 and back["undo"] is None and watched(tmp_path) == {}


def test_apps_that_are_open_hear_of_the_move_and_of_the_undo(room, host, plex, rows, tmp_path):
    tree = tv_apps_library.Snapshot(rows)
    house = tv_apps_client.House(tmp_path / "state", {})
    house.service.library = SimpleNamespace(snapshot=lambda: tree, item=lambda one: tree.items.get(one))
    room.server.tv_apps = house.service
    names = {item.id: item.name for item in tree.items.values()}
    heat, = plex.db.execute("SELECT id FROM metadata_items WHERE title = 'Heat'").fetchone()
    plex.playlist("Friday", heat, account=77)
    links = {name: house.app(name, name).connect() for name in ("Owner", "Kid", "Visitor")}
    try:
        for link in links.values():
            link.hear("ForceKeepAlive")
        seen = host.upload(plex.save().read_bytes())
        host.ask("apply", id=seen["id"])
        told = {name: {names[row["ItemId"]]: row for row in links[name].hear("UserDataChanged")["Data"]["UserDataList"]}
                for name in ("Owner", "Kid")}
        assert told["Owner"]["Heat"]["Played"] and told["Owner"]["Heat"]["IsFavorite"]
        assert told["Kid"]["The Wire"]["UnplayedItemCount"] == 1      # the series an episode belongs to
        added, = links["Kid"].hear("LibraryChanged")["Data"]["ItemsAdded"]
        assert [one.id for one in tv_apps_lists.saved(house.service.store, user_id("Kid"))] == [added]
        assert host.settled()["step"] == "idle"
        host.ask("undo")
        back = links["Owner"].hear("UserDataChanged")["Data"]["UserDataList"]
        assert {names[row["ItemId"]]: row["Played"] for row in back}["Heat"] is False
        assert links["Kid"].hear("LibraryChanged")["Data"]["ItemsRemoved"] == [added]
        house.service.sessions.library_changed(added=["a" * 32])
        for name in ("Visitor", "Owner"):                       # the first they hear of any list is this
            assert links[name].hear("LibraryChanged")["Data"]["ItemsAdded"] == ["a" * 32]
    finally:
        for link in links.values():
            link.close()
        house.close()


def test_what_does_not_come_is_named_with_the_reason(host, plex):
    plex.seen(plex.item(1, "Gone Film", (r"D:\gone.mkv", 77, 90), year=1980), count=1)
    seen = host.upload(plex.save().read_bytes())
    assert seen["preview"]["missing"] == [{"why": "no file here has its name, size or title", "count": 1,
                                           "names": ["Owner: Gone Film (1980)"]}]


@pytest.mark.parametrize(("data", "says"), [
    (b"\x89PNG" + b"x" * 5000, "holiday.png is not a database that can be read"),
    (None, "holiday.png is a database, but not a Plex library"),
])
def test_a_file_that_is_not_plexs_is_explained_and_removed(host, tmp_path, data, says):
    if data is None:
        other = sqlite3.connect(tmp_path / "other.db")
        other.execute("CREATE TABLE holiday (day)")
        other.close()
        data = (tmp_path / "other.db").read_bytes()
    seen = host.upload(data, name="holiday.png")
    assert seen["step"] == "idle" and seen["outcome"]["text"].startswith(says) and left(tmp_path) == []


def test_too_large_or_too_little_room_is_said_before_anything_is_sent(host, tmp_path, monkeypatch):
    status, said = host.ask("start", name="a.db", size=page.LIMIT + 1, modified=1)
    assert status == 413 and "limit 4 GB" in said["error"]
    monkeypatch.setattr(page.shutil, "disk_usage", lambda _path: Disk(TB, TB, 600 * 1024 ** 2))
    status, said = host.ask("start", name="a.db", size=200 * 1024 ** 2, modified=1)
    assert status == 507 and "it needs 713 MB" in said["error"] and left(tmp_path) == []


def test_a_disk_that_fills_up_while_sending_ends_the_move(host, plex, tmp_path, monkeypatch):
    data = plex.save().read_bytes()
    _status, state = host.ask("start", name="a.db", size=len(data), modified=1)
    assert host.piece(state["id"], 0, data[:1000], len(data))[1]["received"] == 1000
    monkeypatch.setattr(page.shutil, "disk_usage", lambda _path: Disk(TB, TB, 1000))
    status, said = host.piece(state["id"], 1000, data[1000:], len(data))
    assert status == 507 and "not enough free space" in said["error"] and left(tmp_path) == []
    assert host.ask("state")[1]["outcome"]["text"] == said["error"]


def test_a_guest_can_neither_send_nor_see_anything(room, host, plex, tmp_path, monkeypatch):
    data = plex.save().read_bytes()
    _status, state = host.ask("start", name="a.db", size=len(data), modified=1)
    monkeypatch.setattr(room.server, "is_host_client", lambda _client: False)
    guest = Browser(room.port, "Guest")
    read = []
    monkeypatch.setattr(page.Mover, "receive", lambda *a: read.append(a))
    assert guest.piece(state["id"], 0, data[:1000], len(data))[0] == 403 and read == []
    for op in ("state", "start", "preview", "apply", "undo", "cancel", "list"):
        assert guest.ask(op, id=state["id"])[0] == 403
    assert host.ask("state")[1]["received"] == 0


def test_a_guests_piece_is_refused_without_reading_it(room, monkeypatch):
    """The refusal comes while the body is still unsent, so nothing of it can have been waited for."""
    monkeypatch.setattr(room.server, "is_host_client", lambda _client: False)
    guest = Browser(room.port, "Guest")
    link = http.client.HTTPConnection("127.0.0.1", room.port, timeout=20)
    try:
        link.putrequest("POST", "/api/update", skip_host=True)
        for name, value in {**guest.head, "Content-Type": "application/octet-stream", "Content-Length": "4000000",
                            "Content-Range": "bytes 0-3999999/4000000", "X-Move-Id": "x"}.items():
            link.putheader(name, value)
        link.endheaders()
        assert link.getresponse().status == 403
    finally:
        link.close()


@pytest.mark.parametrize("wrong", [{"X_CSRF_Token": "nope"}, {"Origin": "http://evil.example"}, {"Cookie": ""}])
def test_a_piece_needs_the_same_checks_as_every_change(host, plex, wrong):
    data = plex.save().read_bytes()
    _status, state = host.ask("start", name="a.db", size=len(data), modified=1)
    assert host.piece(state["id"], 0, data[:1000], len(data), **wrong)[0] == 403
    assert host.ask("state")[1]["received"] == 0


def test_only_pieces_may_be_large(host):
    big = b'{"action": "plex_move", "op": "state", "pad": "' + b"x" * portal.MAX_BODY + b'"}'
    assert host.send("/api/update", big)[0] == 413
    assert host.send("/api/import", b"{}", Content_Length=str(portal.IMPORT_MAX_BODY + 1))[0] == 413
    size = page.PIECE + 1
    _status, state = host.ask("start", name="a.db", size=size, modified=1)
    assert host.piece(state["id"], 0, b"", size, Content_Range=f"bytes 0-{size - 1}/{size}",
                      Content_Length=str(size))[0] == 413


def test_a_second_file_waits_its_turn_and_a_dropped_one_can_carry_on(room, host, plex, tmp_path):
    data = plex.save().read_bytes()
    _status, state = host.ask("start", name="a.db", size=len(data), modified=1)
    host.piece(state["id"], 0, data[:1000], len(data))
    status, said = host.ask("start", name="b.db", size=5, modified=1)
    assert status == 409 and said["error"] == page.BUSY
    now = room.server.plex_mover._clock
    room.server.plex_mover._clock = lambda: now() + page.QUIET          # its page was closed
    status, said = host.ask("start", name="b.db", size=5, modified=1)
    assert status == 409 and "a.db was only partly sent" in said["error"]
    status, again = host.ask("start", name="a.db", size=len(data), modified=1)
    assert status == 200 and again["received"] == 1000 and again["id"] != state["id"]
    assert host.piece(state["id"], 1000, data[1000:], len(data))[0] == 409       # the old page
    assert host.piece(again["id"], 1000, data[1000:], len(data))[0] == 200
    assert host.settled()["step"] == "ready"
    assert host.ask("cancel")[1]["step"] == "idle" and left(tmp_path) == []


def test_a_connection_lost_in_a_piece_keeps_what_arrived(host, plex):
    data = plex.save().read_bytes()
    _status, state = host.ask("start", name="a.db", size=len(data), modified=1)
    link = http.client.HTTPConnection("127.0.0.1", host.port, timeout=20)
    link.putrequest("POST", "/api/update", skip_host=True)
    for name, value in {**host.head, "Content-Type": "application/octet-stream", "Content-Length": str(len(data)),
                        "Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}", "X-Move-Id": state["id"]}.items():
        link.putheader(name, value)
    link.endheaders(data[:3000])
    link.sock.shutdown(1)                       # the browser went away
    assert link.getresponse().status == 400
    link.close()
    assert host.ask("state")[1]["received"] == 3000
    assert host.piece(state["id"], 3000, data[3000:], len(data))[0] == 200
    assert host.settled()["step"] == "ready"


@pytest.mark.parametrize("failure", [ValueError("I/O operation on closed file"), RuntimeError("unforeseen")])
def test_a_piece_that_fails_in_an_unforeseen_way_does_not_block_the_move(room, host, plex, failure):
    data = plex.save().read_bytes()
    _status, state = host.ask("start", name="a.db", size=len(data), modified=1)

    class Stream:
        parts = [data[:1000]]

        def read1(self, _most):
            if self.parts:
                return self.parts.pop()
            raise failure
    with pytest.raises((page.Refused, RuntimeError)):
        room.server.plex_mover.receive(state["id"], 0, 2000, Stream())
    assert host.ask("state")[1]["received"] == 1000
    assert host.piece(state["id"], 1000, data[1000:], len(data))[0] == 200
    assert host.settled()["step"] == "ready"


def test_a_file_left_alone_is_removed_and_the_page_says_so(room, host, tmp_path):
    host.ask("start", name="a.db", size=5000, modified=1)
    now = room.server.plex_mover._clock
    room.server.plex_mover._clock = lambda: now() + page.RECEIVE_KEPT + 1
    ends = time.monotonic() + 10
    while host.ask("state")[1]["step"] != "idle" and time.monotonic() < ends:
        threading.Event().wait(0.2)
    assert left(tmp_path) == [] and "left waiting" in host.ask("state")[1]["outcome"]["text"]


@pytest.mark.parametrize("busy", ["never starts", "is slow"])
def test_a_job_that_runs_out_of_time_says_so_and_changes_nothing(room, host, plex, tmp_path, monkeypatch, busy):
    seen = host.upload(plex.save().read_bytes())
    monkeypatch.setattr(page, "JOB_SECONDS", 0.3)
    free = threading.Event()
    runtime = task_runtime.shared()
    if busy == "never starts":
        for _ in range(task_runtime.LIMITS["disk"]):
            runtime.submit("disk", runtime.scope(), lambda _scope: free.wait(20))
    else:
        run = page.importer.run
        monkeypatch.setattr(page.importer, "run", lambda *a, **k: (free.wait(20), run(*a, **k))[1])
    try:
        assert host.ask("apply", id=seen["id"])[0] == 200
        threading.Event().wait(0.5)
    finally:
        free.set()
    state = host.settled()
    assert (state["step"], state["outcome"]) == ("idle", {"kind": "failed", "text": page.TOO_LONG})
    assert watched(tmp_path) == {} and left(tmp_path) == []


def test_an_undo_that_never_gets_a_turn_can_be_asked_for_again(room, host, plex, tmp_path, monkeypatch):
    seen = host.upload(plex.save().read_bytes())
    host.ask("apply", id=seen["id"])
    assert host.settled()["outcome"]["kind"] == "applied"
    free = threading.Event()
    runtime = task_runtime.shared()
    for _ in range(task_runtime.LIMITS["disk"]):
        runtime.submit("disk", runtime.scope(), lambda _scope: free.wait(20))
    with monkeypatch.context() as short:
        short.setattr(page, "JOB_SECONDS", 0.3)
        host.ask("undo")
        threading.Event().wait(0.5)
        free.set()
        assert host.settled()["outcome"] == {"kind": "failed", "text": page.TOO_LONG}
    assert watched(tmp_path) != {}
    host.ask("undo")
    assert host.settled()["outcome"]["kind"] == "undone" and watched(tmp_path) == {}


def test_a_crashed_rooms_file_goes_at_the_next_start_but_a_running_rooms_stays(room, host, plex, tmp_path):
    host.ask("start", name="a.db", size=5000, modified=1)
    running, = left(tmp_path)
    crashed = running.with_name("run-crashed")
    shutil.copytree(running, crashed)           # the same files, with nobody holding the lock
    page.tidy()
    assert left(tmp_path) == [running]


def test_newer_progress_made_after_the_preview_is_kept(host, plex, tmp_path):
    seen = host.upload(plex.save().read_bytes())
    store = Store(tmp_path / "state" / "tv-apps.sqlite3")
    owner = store.ensure_user("Owner")
    alien = next(key for key, name in _keys(plex).items() if name == "Alien")
    store.put_play(owner.id, Play(alien, 5000.0, last=time.time()))
    host.ask("apply", id=seen["id"])
    assert host.settled()["outcome"]["kind"] == "applied"
    assert store.play(user_id("Owner"), alien).position == 5000.0
    store.close()


def _keys(plex):
    store = Store(plex.path.parent / "unused.sqlite3")
    try:
        return {key: name.split(" (")[0] for key, name in
                move.plan(plex.path, move.library_index_v2.DEFAULT_DB, store).names.items()}
    finally:
        store.close()
