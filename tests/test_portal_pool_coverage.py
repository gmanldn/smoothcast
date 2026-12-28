"""Branch coverage for portal_pool: ledger plumbing, document paging, actions (#3073)."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_pool
import portal_uploads
import share_ledger as sl
from portal_errors import PortalRequestError


class Uploads:
    def __init__(self, root, live=()):
        self.root, self.live = root, {u: {"name": "n.mkv", "size": 3} for u in live}

    def by_id(self, upload_id):
        return self.live.get(upload_id)


class Server:
    def __init__(self, tmp_path, live=(), people=None, **extra):
        self.uploads = Uploads(tmp_path, live)
        self.room = SimpleNamespace(snapshot=lambda: {"participants": people or []})
        self.dispatched = []
        self.__dict__.update(extra)

    def _session_key(self, token):
        return "key-" + token

    def session_display_name(self, key):
        return "Sam"

    def session_participant(self, token):
        return token or None

    def dispatch(self, action, payload):
        self.dispatched.append((action, payload))
        return {"queue": "Queued"}.get(action)


class Handler:
    def __init__(self, server, path="/api/pool", token="p1"):
        self.server, self.path, self.token = server, path, token
        self.sent, self.errors = [], []

    def _cookie_token(self):
        return self.token

    def _send(self, status, body):
        self.sent.append((status, body))

    def _error(self, status, message):
        self.errors.append((status, message))

    def _exception_error(self, exc):
        self.errors.append(("exc", exc))


@pytest.fixture
def ledger(tmp_path):
    return sl.ShareLedger(tmp_path, clock=iter(range(1, 1000)).__next__)


# -- ledger plumbing ---------------------------------------------------------

def test_ledger_for_creates_once_and_handles_missing_parts(tmp_path, monkeypatch):
    assert portal_pool.ledger_for(SimpleNamespace()) is None
    assert portal_pool.ledger_for(SimpleNamespace(uploads=SimpleNamespace(root=None))) is None
    server = Server(tmp_path)
    first = portal_pool.ledger_for(server)
    assert first is server.share_ledger and portal_pool.ledger_for(server) is first

    def boom(_root):
        raise OSError("read-only")
    monkeypatch.setattr(sl, "ShareLedger", boom)
    assert portal_pool.ledger_for(Server(tmp_path)) is None


def test_note_started_records_and_swallows_failures(tmp_path):
    server = Server(tmp_path, live=("u1",))
    portal_pool.note_started(server, 5, "tok")            # non-string id ignored
    assert server.share_ledger.entries() == []
    portal_pool.note_started(server, "u1", "tok")
    row = server.share_ledger.entries()[0]
    assert (row["upload_id"], row["contributor"], row["participant"]) == ("u1", "Sam", "tok")
    portal_pool.note_started(SimpleNamespace(), "u1", "tok")  # no ledger, no raise
    server.uploads = None                                    # by_id fails -> swallowed
    portal_pool.note_started(server, "u2", "tok")


def test_note_finished_branches(tmp_path, ledger):
    portal_pool.note_finished(SimpleNamespace(), "u1", complete=True)
    server = Server(tmp_path, share_ledger=ledger)
    portal_pool.note_finished(server, 7, complete=True)
    ledger.note_started("u1", "a.mkv", 1, "Sam", "p1")
    portal_pool.note_finished(server, "u1", complete=False)
    assert ledger.entries()[0]["state"] == "incomplete"
    portal_pool.note_finished(server, "u1", complete=True)
    assert ledger.entries()[0]["state"] == "complete"
    server.share_ledger = SimpleNamespace(note_complete=lambda _u: 1 / 0)
    portal_pool.note_finished(server, "u1", complete=True)  # swallowed


# -- document ----------------------------------------------------------------

def _seed(server, ledger):
    ledger.note_started("rcv", "Live.mkv", 10, "Sam", "p1")      # still uploading
    ledger.note_started("exp", "Expired.mkv", 10, "Jo", "p2")    # never cancelled, swept
    ledger.note_started("ok", "Song.flac", 5, "Jo", "p2")
    ledger.note_complete("ok")
    ledger.note_started("gone", "Gone.mp4", 7, "", "p1")
    ledger.note_complete("gone")
    ledger.note_started("bad", "x.exe", 1, "Jo", "p2")           # unsupported suffix
    server.uploads.live["rcv"] = {}
    (Path(server.uploads.root) / "ok.flac").write_bytes(b"x")


def test_document_shared_rows_states_and_asks(tmp_path, ledger):
    people = [{"id": "p2", "online": True}, {"id": "p1", "online": False}]
    server = Server(tmp_path, people=people, share_ledger=ledger)
    _seed(server, ledger)
    ledger.ask(sl.entry_id("gone"), "Priya")
    ledger.ask(sl.entry_id("exp"), "Priya")
    doc = portal_pool.document(server, "p1", "video", "", 0)
    rows = {r["title"]: r for r in doc["items"]}
    assert set(rows) == {"Live.mkv", "Expired.mkv", "Gone.mp4"}   # x.exe skipped, Song is music
    assert rows["Live.mkv"]["state"] == "receiving"
    assert rows["Expired.mkv"]["state"] == "incomplete"           # swept: marked stopped
    assert rows["Gone.mp4"]["state"] == "gone" and rows["Gone.mp4"]["from"] == "Someone"
    assert rows["Gone.mp4"]["asked_by"] == "Priya" and rows["Gone.mp4"]["mine"] is True
    assert rows["Expired.mkv"]["from_here"] is True and rows["Expired.mkv"]["mine"] is False
    assert rows["Live.mkv"]["from_here"] is False
    assert {a["title"] for a in doc["asks"]} == {"Gone.mp4"}      # only p1's own files
    assert doc["counts"] == {"video": 3, "music": 1, "pictures": 0, "other": 0}
    assert doc["libraries"] is False and doc["next"] is None
    music = portal_pool.document(server, "", "music", "", 0)
    assert [r["state"] for r in music["items"]] == ["ready"]
    assert music["items"][0]["mine"] is False and music["asks"] == []


def test_document_search_cursor_and_unknown_kind(tmp_path, ledger):
    server = Server(tmp_path, share_ledger=ledger)
    _seed(server, ledger)
    hit = portal_pool.document(server, "", "nonsense", "  gone   ", 0)
    assert hit["kind"] == "video" and [r["title"] for r in hit["items"]] == ["Gone.mp4"]
    assert portal_pool.document(server, "", "video", "zzz", 0)["items"] == []
    assert portal_pool.document(server, "", "video", "", 5)["items"] == []  # later pages: library only


def test_document_room_snapshot_failure_is_tolerated(tmp_path, ledger):
    server = Server(tmp_path, share_ledger=ledger)
    server.room = SimpleNamespace(snapshot=lambda: (_ for _ in ()).throw(RuntimeError("x")))
    ledger.note_started("a", "A.mkv", 1, "Jo", "p2")
    assert portal_pool.document(server, "", "video", "", 0)["items"][0]["from_here"] is False


class Browser:
    def __init__(self, copies=True, fail=False, has_pool=True):
        self.fail, self.calls = fail, []
        if has_pool:
            self.pool = self._pool
        self.copies = copies

    def libraries(self):
        if self.fail:
            raise RuntimeError("index busy")
        return {"origins": [
            {"id": "o1", "name": "", "online": 1,
             "folders": [{"label": "Movies", "count": 3}, {"label": "TV", "count": None}]},
            {"id": "o2", "name": "Study", "online": False}]}

    def _pool(self, kind, cursor, limit=None, text=""):
        self.calls.append((kind, cursor, limit, text))
        item = {"id": "k1", "kind": "video", "title": "Alien", "size": 9, "artist": "Ridley",
                "show": "Nostromo", "copies": [
                    {"online": False, "origin": "o2", "origin_name": "Study"},
                    {"online": True, "origin": "local", "origin_name": None}] if self.copies else []}
        return {"counts": {"video": 4, "music": 1, "podcast": 2}, "items": [item], "next": "c2"}


def test_document_merges_library_rows_nodes_and_wants(tmp_path, ledger):
    ledger.want("k1", "Alien", "o2", "Study", "Jo")
    browser = Browser()
    server = Server(tmp_path, share_ledger=ledger, library_browser=browser)
    doc = portal_pool.document(server, "", "video", "ali", 2)
    assert doc["libraries"] is True and doc["next"] == "c2"
    assert doc["counts"] == {"video": 4, "music": 1, "pictures": 0, "other": 2}
    assert doc["nodes"][0] == {"id": "o1", "name": "Another computer", "online": True,
                               "files": 3, "folders": ["Movies", "TV"]}
    assert doc["nodes"][1]["files"] == 0 and doc["nodes"][1]["online"] is False
    row = doc["items"][0]
    assert (row["state"], row["local"], row["wanted_by"], row["copies"]) == ("ready", True, "Jo", 2)
    assert row["credit"] == "Ridley · Nostromo" and row["from"] == "Another computer"
    assert browser.calls == [("video", 2, None, "ali")]
    # other kinds ask only for totals
    other = portal_pool.document(server, "", "pictures", "", 0)
    assert other["items"] == [] and browser.calls[-1] == (None, 0, 1, "")


def test_library_row_away_and_defaults():
    row = portal_pool._library_row({"id": "z", "copies": [{"online": False, "origin_name": "Den"}]}, {})
    assert (row["state"], row["note"], row["from"], row["title"], row["kind"]) == (
        "away", "Its computer is away", "Den", "Untitled", "other")
    empty = portal_pool._library_row({"id": "z"}, {})
    assert empty["copies"] == 0 and empty["local"] is False and empty["wanted_by"] == ""


def test_document_library_fault_keeps_upload_history(tmp_path, ledger):
    ledger.note_started("a", "A.mkv", 1, "Jo", "p2")
    for browser in (Browser(fail=True), Browser(has_pool=False)):
        server = Server(tmp_path, share_ledger=ledger, library_browser=browser)
        doc = portal_pool.document(server, "", "video", "", 0)
        assert [r["title"] for r in doc["items"]] == ["A.mkv"]
        assert doc["next"] is None
    assert doc["nodes"] and doc["libraries"] is True      # no pool(): nodes still listed


# -- network -------------------------------------------------------------------

class Sampler:
    def sample(self, address):
        return {"address": address}


def test_network_document_marks_mesh_membership():
    nodes = [SimpleNamespace(node_id="n1", name="Den"), SimpleNamespace(node_id="n2", name="Loft")]
    feed = SimpleNamespace(_publisher=SimpleNamespace(view=SimpleNamespace(nodes=nodes)))
    directory = SimpleNamespace(snapshot=lambda: [{"id": "n1"}, {"id": "x", "name": "LOFT"},
                                                  {"id": "y", "name": "Attic"}, {"id": "w"}])
    server = SimpleNamespace(network_sampler=Sampler(), server_address=("10.0.0.2", 80),
                             mesh_feed=feed, peer_directory=directory)
    doc = portal_pool.network_document(server)
    assert [p["joined"] for p in doc["peers"]] == [True, True, False, False]
    assert doc["link"] == {"address": "10.0.0.2"} and doc["mesh_running"] and doc["discovery"]


def test_network_document_without_mesh_or_directory(monkeypatch):
    server = SimpleNamespace(server_address=("::1", 80))
    monkeypatch.setattr(portal_pool.network_conditions, "Sampler", Sampler)
    doc = portal_pool.network_document(server)
    assert isinstance(server.network_sampler, Sampler)
    assert doc["peers"] == [] and doc["mesh_running"] is False and doc["discovery"] is False
    # a feed lacking the publisher view degrades to "not joined", not a crash
    server.mesh_feed, server.peer_directory = object(), SimpleNamespace(snapshot=lambda: [{"id": "a"}])
    assert portal_pool.network_document(server)["peers"] == [{"id": "a", "joined": False}]


# -- GET -----------------------------------------------------------------------

def test_get_routes_and_cursor_parsing(tmp_path, ledger):
    server = Server(tmp_path, share_ledger=ledger)
    assert portal_pool.get(Handler(server), "/api/other") is False
    h = Handler(server, "/api/pool?kind=music&q=a&cursor=-4")
    assert portal_pool.get(h, "/api/pool") is True
    assert h.sent[0][1]["kind"] == "music"
    h = Handler(server, "/api/pool?cursor=abc", token=None)
    portal_pool.get(h, "/api/pool")
    assert h.sent[0][1]["kind"] == "video"
    server.network_sampler, server.server_address = Sampler(), ("h", 1)
    h = Handler(server, "/api/network")
    assert portal_pool.get(h, "/api/network") and h.sent[0][1]["ok"] is True


# -- POST ----------------------------------------------------------------------

def test_post_rejects_bad_actions_and_ids(tmp_path, ledger):
    server = Server(tmp_path, share_ledger=ledger)
    h = Handler(server)
    portal_pool.post(h, {"action": "explode", "id": "x"})
    portal_pool.post(h, {"action": "ask", "id": 5})
    portal_pool.post(h, {"action": "ask", "id": ""})
    portal_pool.post(h, {"action": "ask", "id": "x" * 129})
    portal_pool.post(Handler(Server(tmp_path / "missing", share_ledger=None)), {"action": "ask", "id": "x"})
    assert [e[0] for e in h.errors] == [400, 404, 404, 404]
    h2 = Handler(SimpleNamespace(uploads=None, _session_key=lambda t: t,
                                 session_display_name=lambda k: None))
    portal_pool.post(h2, {"action": "ask", "id": "x"})
    assert h2.errors[0][0] == 404


def test_post_ask_and_dismiss(tmp_path, ledger):
    server = Server(tmp_path, share_ledger=ledger)
    ledger.note_started("u1", "A.mkv", 1, "Jo", "p1")
    ledger.note_started("u2", "B.mkv", 1, "", "p1")
    h = Handler(server)
    portal_pool.post(h, {"action": "ask", "id": sl.entry_id("u1")})
    assert "Asked Jo" in h.sent[0][1]["message"]
    portal_pool.post(h, {"action": "ask", "id": sl.entry_id("u2")})
    assert "the person who shared it" in h.sent[1][1]["message"]
    portal_pool.post(h, {"action": "ask", "id": "unknown"})
    assert h.errors[0][0] == 404
    portal_pool.post(h, {"action": "dismiss", "id": sl.entry_id("u1")})
    assert h.sent[2] == (200, {"ok": True})
    portal_pool.post(h, {"action": "dismiss", "id": sl.entry_id("u1")})
    assert h.sent[3] == (404, {"ok": False})


def test_post_want_and_unwant(tmp_path, ledger):
    copy = {"title": "Alien", "origin": "o2", "origin_name": ""}
    browser = SimpleNamespace(known_copy=lambda key: copy if key == "k1" else None)
    server = Server(tmp_path, share_ledger=ledger, library_browser=browser)
    h = Handler(server)
    portal_pool.post(h, {"action": "want", "id": "k1"})
    assert "its computer" in h.sent[0][1]["message"] and ledger.wants()["k1"]["by"] == "Sam"
    portal_pool.post(h, {"action": "want", "id": "nope"})
    server.library_browser = None
    portal_pool.post(h, {"action": "want", "id": "k1"})
    assert [e[0] for e in h.errors] == [404, 404]
    portal_pool.post(h, {"action": "unwant", "id": "k1"})
    assert h.sent[1] == (200, {"ok": True}) and ledger.wants() == {}


def test_post_play_queues_completed_upload(tmp_path, ledger):
    server = Server(tmp_path, share_ledger=ledger)
    ledger.note_started("u1", "Film.mkv", 1, "Jo", "p1")
    ledger.note_started("u2", "Song.flac", 1, "Jo", "p1")
    ledger.note_complete("u2")
    h = Handler(server)
    portal_pool.post(h, {"action": "play", "id": sl.entry_id("u1")})     # not complete
    portal_pool.post(h, {"action": "play", "id": "missing"})
    assert [e[0] for e in h.errors] == [404, 404]
    # A completed ledger entry is not evidence that the bytes still exist.
    portal_pool.post(h, {"action": "play", "id": sl.entry_id("u2")})
    assert h.errors[-1][0] == 404 and server.dispatched == []
    (tmp_path / "u2.flac").write_bytes(b"x")
    portal_pool.post(h, {"action": "play", "id": sl.entry_id("u2")})
    assert server.dispatched == [("queue_add", {"path": "u2.flac", "name": "Song.flac",
                                                "_portal_auth_key": "key-p1"})]
    assert h.sent[0] == (200, {"ok": True, "message": "Added to the queue."})
    server.dispatch = lambda a, p: "Queued Song"
    portal_pool.post(h, {"action": "play", "id": sl.entry_id("u2")})
    assert h.sent[1][1]["message"] == "Queued Song"


@pytest.mark.parametrize("exc", [PortalRequestError(409, "busy"), portal_uploads.UploadError(400, "bad")])
def test_post_play_reports_dispatch_errors(tmp_path, ledger, exc):
    server = Server(tmp_path, share_ledger=ledger)
    ledger.note_started("u2", "Song.flac", 1, "Jo", "p1")
    ledger.note_complete("u2")
    (tmp_path / "u2.flac").write_bytes(b"x")
    server.dispatch = lambda a, p: (_ for _ in ()).throw(exc)
    h = Handler(server)
    portal_pool.post(h, {"action": "play", "id": sl.entry_id("u2")})
    assert h.errors == [("exc", exc)]


def test_document_without_any_ledger_is_empty_not_an_error():
    server = SimpleNamespace()
    doc = portal_pool.document(server, "p1", "video", "", 0)
    assert doc["items"] == [] and doc["asks"] == [] and doc["libraries"] is False
