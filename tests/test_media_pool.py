"""#2093: share history, link readings and the Media pool HTTP surface."""
from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition
import network_conditions as nc
import portal
import portal_network_panel
import portal_pool
import portal_pool_panel
import portal_uploads
import share_ledger as sl

PIN = "234567"


# -- ledger ----------------------------------------------------------------------

def test_ledger_survives_restart_and_never_leaves_a_transfer_receiving(tmp_path):
    ledger = sl.ShareLedger(tmp_path)
    ledger.note_started("u1", "Film.mkv", 10, "Sam", "p1")
    ledger.note_started("u2", "Song.flac", 5, "Jo", "p2")
    ledger.note_complete("u2")
    again = sl.ShareLedger(tmp_path)
    states = {e["upload_id"]: e["state"] for e in again.entries()}
    assert states == {"u1": "incomplete", "u2": "complete"}
    if os.name != "nt":  # POSIX permission bits do not exist on Windows
        assert (tmp_path / sl.FILE_NAME).stat().st_mode & 0o777 == 0o600
    again.note_stopped("u2")                               # a finished file stays finished
    assert {e["upload_id"]: e["state"] for e in again.entries()}["u2"] == "complete"


def test_ask_is_cleared_by_a_fresh_copy_and_only_the_sharer_may_decline(tmp_path):
    ledger = sl.ShareLedger(tmp_path)
    ledger.note_started("u1", "Film.mkv", 10, "Sam", "p1")
    ledger.note_stopped("u1")
    public = sl.entry_id("u1")
    assert "u1" not in public and ledger.ask(public, "Priya")["asked_by"] == "Priya"
    assert ledger.ask("nope", "Priya") is None
    assert ledger.dismiss(public, "someone-else") is False and ledger.dismiss(public, "p1") is True
    ledger.ask(public, "Priya")
    ledger.note_started("u9", "Film.mkv", 10, "Sam", "p1")   # same file sent again
    ledger.note_complete("u9")
    assert all(not e["asked_by"] for e in ledger.entries())


def test_corrupt_ledger_is_set_aside_not_overwritten(tmp_path):
    (tmp_path / sl.FILE_NAME).write_text("{not json", "utf-8")
    ledger = sl.ShareLedger(tmp_path)
    assert ledger.entries() == [] and (tmp_path / (sl.FILE_NAME + ".bad")).exists()
    assert ledger.want("k", "Alien", "o1", "Study", "Jo") and ledger.wants()["k"]["by"] == "Jo"
    ledger.unwant("k")
    assert ledger.wants() == {}


# -- link readings ------------------------------------------------------------------

class FakePsutil:
    def __init__(self):
        self.recv, self.sent = 1000, 500

    def net_if_addrs(self):
        return {"wlp2s0": [SimpleNamespace(address="192.168.1.5", netmask="255.255.255.0")]}

    def net_if_stats(self):
        return {"wlp2s0": SimpleNamespace(isup=True, speed=0)}

    def net_io_counters(self, pernic=True):
        return {"wlp2s0": SimpleNamespace(bytes_recv=self.recv, bytes_sent=self.sent,
                                          errin=0, errout=0, dropin=0, dropout=0)}


def test_sampler_reports_rates_wifi_and_neighbours_without_guessing(tmp_path):
    wireless, arp = tmp_path / "wireless", tmp_path / "arp"
    wireless.write_text("h1\nh2\nwlp2s0: 0000   35.  -62.  -256        0      0      0\n", "ascii")
    arp.write_text("IP HW Flags HWaddr Mask Device\n"
                   "192.168.1.1 0x1 0x2 aa:bb * wlp2s0\n192.168.1.9 0x1 0x0 00:00 * wlp2s0\n", "ascii")
    now = [10.0]
    fake = FakePsutil()
    sampler = nc.Sampler(psutil=fake, clock=lambda: now[0], wireless=wireless, arp=arp)
    first = sampler.sample("192.168.1.5")
    assert first["kind"] == "wifi" and first["network"] == "192.168.1.0/24"
    assert first["rx_bps"] is None and first["speed_mbps"] is None      # nothing measured yet
    assert first["wifi"] == {"quality_percent": 50, "level_dbm": -62} and first["neighbours"] == 1
    assert "fair" in first["summary"]
    now[0], fake.recv, fake.sent = 12.0, 1000 + 2500, 500 + 250
    second = sampler.sample("192.168.1.5")
    assert (second["rx_bps"], second["tx_bps"], second["errors_per_s"]) == (10000, 1000, 0.0)
    assert sampler.sample("192.168.1.5") == second                      # cached inside one second
    missing = nc.Sampler(psutil=fake, clock=lambda: now[0]).sample("10.9.9.9")
    assert missing["available"] is False and missing["rx_bps"] is None


# -- HTTP ---------------------------------------------------------------------------

class Library:
    def libraries(self):
        return {"origins": [{"id": "o1", "name": "Attic", "online": False,
                             "folders": [{"label": "Films", "count": 2}]}]}

    def pool(self, kind=None, offset=0, limit=120, text=""):
        items = [{"id": "k1", "kind": "video", "title": "Alien", "artist": None, "album": None,
                  "show": None, "duration": 60, "size": 5,
                  "copies": [{"origin": "o1", "origin_name": "Attic", "online": False}]}]
        return {"items": items if kind == "video" else [], "counts": {"video": 1}, "next": None}

    def known_copy(self, key):
        return {"title": "Alien", "origin": "o1", "origin_name": "Attic"} if key == "k1" else None


class Rig:
    def __init__(self, root):
        self.calls = []
        self.server = portal._PortalHTTPServer(
            ("127.0.0.1", 0), PIN, self.dispatch, uploads=portal_uploads.UploadManager(root))
        self.server.library_browser = Library()
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()
        self.base = {"Host": f"127.0.0.1:{self.port}", "Origin": f"http://127.0.0.1:{self.port}",
                     "Content-Type": "application/json"}

    def dispatch(self, action, payload):
        self.calls.append((action, payload))
        return {"queue": []} if action == "status" else "Added to the queue."

    def call(self, method, path, body=None, headers=None):
        c = HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, None if body is None else json.dumps(body), {**self.base, **(headers or {})})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r, (json.loads(raw) if raw else None)

    def login(self, name):
        r, data = self.call("POST", "/api/login", {"pin": PIN, "name": name})
        return {"Cookie": r.getheader("Set-Cookie").split(";")[0], "X-CSRF-Token": data["csrf"]}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def test_pool_lists_history_and_libraries_and_guards_every_action(tmp_path):
    rig = Rig(tmp_path)
    try:
        assert rig.call("GET", "/api/pool")[0].status in (401, 403)
        sam, priya = rig.login("Sam"), rig.login("Priya")
        token = sam["Cookie"].split("=", 1)[1]
        ledger = portal_pool.ledger_for(rig.server)
        ledger.note_started("up-ok", "Holiday.mp4", 3, "Sam", rig.server.session_participant(token))
        (tmp_path / "up-ok.mp4").write_bytes(b"abc")
        ledger.note_complete("up-ok")
        ledger.note_started("up-half", "Gig.mkv", 9, "Sam", rig.server.session_participant(token))
        ledger.note_stopped("up-half")

        r, doc = rig.call("GET", "/api/pool?kind=video", headers=priya)
        assert r.status == 200 and doc["counts"] == {"video": 3, "music": 0, "pictures": 0, "other": 0}
        rows = {row["title"]: row for row in doc["items"]}
        assert rows["Holiday.mp4"]["state"] == "ready" and rows["Gig.mkv"]["state"] == "incomplete"
        assert rows["Alien"]["state"] == "away" and rows["Alien"]["from"] == "Attic"
        assert doc["nodes"] == [{"id": "o1", "name": "Attic", "online": False, "files": 2,
                                 "folders": ["Films"]}]
        text = json.dumps(doc)
        assert "up-ok" not in text and "up-half" not in text and str(tmp_path) not in text

        half, ok = rows["Gig.mkv"]["id"], rows["Holiday.mp4"]["id"]
        assert rig.call("POST", "/api/pool", {"action": "ask", "id": half},
                        {"Cookie": priya["Cookie"]})[0].status == 403          # no CSRF token
        r, data = rig.call("POST", "/api/pool", {"action": "ask", "id": half}, priya)
        assert r.status == 200 and "Sam" in data["message"]
        assert rig.call("GET", "/api/pool", headers=priya)[1]["asks"] == []     # only the sharer is asked
        asks = rig.call("GET", "/api/pool", headers=sam)[1]["asks"]
        assert [(a["title"], a["by"]) for a in asks] == [("Gig.mkv", "Priya")]
        assert rig.call("POST", "/api/pool", {"action": "dismiss", "id": half}, priya)[0].status == 404
        assert rig.call("POST", "/api/pool", {"action": "dismiss", "id": half}, sam)[0].status == 200

        assert rig.call("POST", "/api/pool", {"action": "play", "id": half}, priya)[0].status == 404
        assert rig.call("POST", "/api/pool", {"action": "play", "id": ok}, priya)[0].status == 200
        action, payload = [c for c in rig.calls if c[0] == "queue_add"][-1]
        assert payload["path"] == "up-ok.mp4" and payload["name"] == "Holiday.mp4"

        assert rig.call("POST", "/api/pool", {"action": "want", "id": "nope"}, priya)[0].status == 404
        assert rig.call("POST", "/api/pool", {"action": "want", "id": "k1"}, priya)[0].status == 200
        doc = rig.call("GET", "/api/pool?kind=video", headers=sam)[1]
        assert next(row for row in doc["items"] if row["title"] == "Alien")["wanted_by"] == "Priya"
        assert rig.call("POST", "/api/pool", {"action": "bogus", "id": "k1"}, priya)[0].status == 400

        r, net = rig.call("GET", "/api/network", headers=sam)
        assert r.status == 200 and net["mesh_running"] is False and net["link"]["address"] == "127.0.0.1"
        assert rig.call("GET", "/api/network")[0].status in (401, 403)
    finally:
        rig.close()


def test_room_member_can_delete_another_members_managed_media(tmp_path):
    import hashlib
    import media_catalogue

    rig = Rig(tmp_path)
    try:
        alice, bob = rig.login("Alice"), rig.login("Bob")
        upload_id = "a" * 32
        payload = b"room media"
        stored = tmp_path / (upload_id + ".mkv")
        stored.write_bytes(payload)
        rig.server.uploads._media_catalogue().put(media_catalogue.MediaRecord(
            upload_id, hashlib.sha256(payload).hexdigest(), len(payload),
            "Film.mkv", "published", upload_id))
        ledger = portal_pool.ledger_for(rig.server)
        ledger.note_started(upload_id, "Film.mkv", len(payload), "Alice", "alice")
        ledger.note_complete(upload_id)
        action = {"action": "remove", "id": sl.entry_id(upload_id)}
        assert rig.call("POST", "/api/pool", action)[0].status in (401, 403)
        assert rig.call("POST", "/api/pool", action, {"Cookie": bob["Cookie"]})[0].status == 403
        assert stored.exists()
        # Its background mesh-cache copy goes with it; other cached media stays (#5547).
        import mesh_upload_cache
        cache = tmp_path / "house"
        rig.server.library_browser.cache_dir = cache
        assert mesh_upload_cache.store(stored, cache, 1 << 30) == "cached"
        other = cache / ("0" * 32 + ".mp4")
        other.write_bytes(b"someone else's")
        assert rig.call("POST", "/api/pool", action, bob)[0].status == 200
        assert not stored.exists()
        assert [p.name for p in cache.iterdir()] == [other.name]
        for session in (alice, bob):
            doc = rig.call("GET", "/api/pool?kind=video", headers=session)[1]
            assert {row["title"] for row in doc["items"]} == {"Alien"}
            assert doc["counts"]["video"] == 1
        assert sl.ShareLedger(tmp_path).entries() == []
    finally:
        rig.close()


def test_room_removal_refuses_queued_media_and_unknown_ids_over_http(tmp_path):
    """Both browsers keep seeing queued media; removal succeeds once it is released (#5470)."""
    import hashlib
    import media_catalogue

    rig = Rig(tmp_path)
    try:
        alice, bob = rig.login("Alice"), rig.login("Bob")
        upload_id = "e" * 32
        payload = b"room media"
        stored = tmp_path / (upload_id + ".mkv")
        stored.write_bytes(payload)
        original = tmp_path / "library-original.mkv"
        original.write_bytes(payload)
        rig.server.uploads._media_catalogue().put(media_catalogue.MediaRecord(
            upload_id, hashlib.sha256(payload).hexdigest(), len(payload),
            "Film.mkv", "published", upload_id))
        ledger = portal_pool.ledger_for(rig.server)
        ledger.note_started(upload_id, "Film.mkv", len(payload), "Alice", "alice")
        ledger.note_complete(upload_id)
        item_id = sl.entry_id(upload_id)
        remove = {"action": "remove", "id": item_id}

        def rows(session):
            doc = rig.call("GET", "/api/pool?kind=video", headers=session)[1]
            return [row for row in doc["items"] if row["id"] == item_id]

        for bogus in (str(original), "../" + upload_id, "f" * 32, sl.entry_id("f" * 32)):
            assert rig.call("POST", "/api/pool", {"action": "remove", "id": bogus}, bob)[0].status == 404
        assert stored.exists() and original.exists()

        assert rig.server.uploads.pin_queue_paths([str(stored)])
        assert rig.call("POST", "/api/pool", remove, bob)[0].status == 409
        assert stored.exists()
        for session in (alice, bob):
            assert len(rows(session)) == 1

        rig.server.uploads.confirm_queue_checkpoint()
        rig.server.uploads.pin_queue_paths([])
        assert rig.call("POST", "/api/pool", remove, bob)[0].status == 200
        assert not stored.exists() and original.exists()
        for session in (alice, bob):
            assert rows(session) == []
        assert rig.call("POST", "/api/pool", remove, alice)[0].status == 404
        ledger.note_complete(upload_id)  # a late completion cannot resurrect the row
        assert rows(alice) == []
        assert sl.ShareLedger(tmp_path).entries() == []
    finally:
        rig.close()


def test_stale_room_media_play_cannot_queue_missing_bytes(tmp_path):
    rig = Rig(tmp_path)
    try:
        alice, bob = rig.login("Alice"), rig.login("Bob")
        upload_id = "c" * 32
        stored = tmp_path / (upload_id + ".mkv")
        stored.write_bytes(b"room media")
        token = alice["Cookie"].split("=", 1)[1]
        ledger = portal_pool.ledger_for(rig.server)
        ledger.note_started(upload_id, "Film.mkv", 10, "Alice",
                            rig.server.session_participant(token))
        ledger.note_complete(upload_id)
        item_id = sl.entry_id(upload_id)
        action = {"action": "play", "id": item_id}
        for session in (alice, bob):
            response, doc = rig.call("GET", "/api/pool?kind=video", headers=session)
            assert response.status == 200
            assert next(row for row in doc["items"] if row["id"] == item_id)["state"] == "ready"
        assert rig.call("POST", "/api/pool", action, bob)[0].status == 200

        # The file can disappear before another browser's existing button is clicked.
        stored.unlink()
        before = list(rig.calls)
        for session in (alice, bob):
            assert rig.call("POST", "/api/pool", action, session)[0].status == 404
            response, doc = rig.call("GET", "/api/pool?kind=video", headers=session)
            assert response.status == 200
            assert next(row for row in doc["items"] if row["id"] == item_id)["state"] == "gone"
        assert rig.calls == before
    finally:
        rig.close()


def test_failed_room_removal_does_not_allow_stale_play(tmp_path, monkeypatch):
    import hashlib
    import media_catalogue

    rig = Rig(tmp_path)
    try:
        alice, bob = rig.login("Alice"), rig.login("Bob")
        upload_id = "d" * 32
        payload = b"room media"
        stored = tmp_path / (upload_id + ".mkv")
        stored.write_bytes(payload)
        rig.server.uploads._media_catalogue().put(media_catalogue.MediaRecord(
            upload_id, hashlib.sha256(payload).hexdigest(), len(payload),
            "Film.mkv", "published", upload_id))
        ledger = portal_pool.ledger_for(rig.server)
        ledger.note_started(upload_id, "Film.mkv", len(payload), "Alice", "alice")
        ledger.note_complete(upload_id)
        item_id = sl.entry_id(upload_id)
        remove = {"action": "remove", "id": item_id}
        play = {"action": "play", "id": item_id}

        def fail_save(*args, **kwargs):
            raise OSError("injected ledger write failure")

        with monkeypatch.context() as m:
            m.setattr(sl.store, "replace_bytes", fail_save)
            assert rig.call("POST", "/api/pool", remove, bob)[0].status == 507
        assert not stored.exists()
        assert len(ledger.entries()) == 1
        before = list(rig.calls)
        assert rig.call("POST", "/api/pool", play, alice)[0].status == 404
        assert rig.calls == before
        assert rig.call("POST", "/api/pool", remove, bob)[0].status == 200
        for session in (alice, bob):
            response, doc = rig.call("GET", "/api/pool?kind=video", headers=session)
            assert response.status == 200
            assert all(row["id"] != item_id for row in doc["items"])
            assert doc["counts"]["video"] == 1
        assert sl.ShareLedger(tmp_path).entries() == []
    finally:
        rig.close()


def test_magnet_is_listed_from_the_journal_without_secrets_or_actions(tmp_path):
    """#9122: a magnet is a pool entry as soon as it is journaled, and after a restart."""
    digest = "0123456789abcdef0123456789abcdef01234567"
    magnet = "magnet:?xt=urn:btih:" + digest
    release = threading.Event()

    class Held:
        def capabilities(self):
            return {"magnet": True, "youtube": True}

        def acquire(self, source, directory, stage, progress, cancelled):
            release.wait(5)
            raise link_acquisition.LinkError(502, "secret provider detail")

    def jobs():
        return link_acquisition.LinkJobs(tmp_path / "links", Held(), lambda *_: None, lambda _o: True)

    rig = Rig(tmp_path)
    try:
        sam = rig.login("Sam")
        host = rig.server.host_session_key
        rig.server.link_jobs = links = jobs()

        def magnets(headers=sam):
            doc = rig.call("GET", "/api/pool?kind=video", headers=headers)[1]
            text = json.dumps(doc)
            assert digest not in text and "magnet:" not in text and str(tmp_path) not in text
            assert "secret provider detail" not in text
            return [row for row in doc["items"] if row["source"] == "magnet"], doc

        ident = links.submit(host, magnet, "request-0001")
        links.submit(host, "https://youtu.be/abcdefghijk", "request-0002")
        rows, doc = magnets()
        assert [row["id"] for row in rows] == ["magnet-" + ident]
        assert rows[0]["state"] in ("waiting", "downloading") and doc["counts"]["video"] == 2
        for action in ("play", "remove", "ask"):
            assert rig.call("POST", "/api/pool", {"action": action, "id": rows[0]["id"]},
                            sam)[0].status == 404
        links.close()
        release.set()
        deadline = time.monotonic() + 5
        while links._journal is not None and time.monotonic() < deadline:  # the old worker holds the lock
            time.sleep(0.02)

        rig.server.link_jobs = links = jobs()
        try:
            rows, _doc = magnets()
            assert [(row["id"], row["state"]) for row in rows] == [("magnet-" + ident, "failed")]
        finally:
            links.close()
    finally:
        release.set()
        rig.close()


def test_panels_are_served_once_without_external_assets():
    page = portal._page().decode("utf-8")
    assert page.count('id="mediaPanel"') == 1 and page.count('id="netMap"') == 1
    assert 'href="#mediaPanel"' in page and "SC_NETWORK_PANEL" not in page
    for panel in (portal_pool_panel.panel_html(), portal_network_panel.panel_html()):
        assert "http://" not in panel.replace('/^http:\\/\\/', "") and "https://" not in panel
        assert "innerHTML" not in panel and "#" + "fff" not in panel


def test_library_pool_pages_shared_files_by_title_without_paths(tmp_path):
    import library_folders as lf
    import library_index_v2 as li
    import mesh_library
    import replica_store as rs
    lib = tmp_path / "films"
    lib.mkdir()
    for i, title in enumerate(["Alien (1979)", "Brazil (1985)", "Charade (1963)"]):
        (lib / f"{title}.mkv").write_bytes(bytes([i + 7]) * (60 + i))
    indexer = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    indexer.set_folders([lf.LibraryFolder("f_1", str(lib), "Films", "video", True)])
    indexer.scan_all()
    mesh = mesh_library.MeshLibrary(indexer, store=rs.ReplicaStore(tmp_path / "r.sqlite3"))
    first = mesh.pool("video", 0, 2)
    assert [item["title"] for item in first["items"]] == ["Alien", "Brazil"] and first["next"] == 2
    assert first["counts"] == {"video": 3}
    assert first["items"][0]["copies"] == [{"origin": "local", "origin_name": "This computer", "online": True}]
    assert [item["title"] for item in mesh.pool("video", 2, 2)["items"]] == ["Charade"]
    assert [item["title"] for item in mesh.pool("video", text="raz")["items"]] == ["Brazil"]
    assert mesh.pool("music")["items"] == [] and str(tmp_path) not in json.dumps(first)
    key = first["items"][0]["id"]
    assert mesh.known_copy("missing") is None
    assert mesh.known_copy(key) is None or mesh.known_copy(key)["title"] == "Alien"


def test_media_pool_panel_radii_use_shared_web_tokens():
    html = portal_pool_panel.panel_html()
    assert "999px" not in html and "border-radius:14px" not in html
    assert "border-radius:12px" not in html
    assert "var(--sc-radius-pill)" in html and "var(--sc-radius-md)" in html


def test_network_panel_radii_use_shared_web_tokens():
    import portal_network_panel
    css = portal_network_panel.panel_html()
    assert "var(--sc-radius-pill)" in css and "var(--sc-radius-sm)" in css
    assert "border-radius:999px" not in css and "border-radius:12px" not in css


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_source_uploads_lists_magnet_downloads_like_uploads():
    """#9122: the Source filter must not hide magnets under Uploads."""
    html = portal_pool_panel.panel_html()
    start = "  function visibleRows(){"
    visible = start + html.split(start, 1)[1].split("  function renderRows(){", 1)[0]
    script = """
const availability={value:"all"},source={value:"all"},sort={value:"title-asc"};
const loaded=[{id:"a",title:"a",source:"shared"},{id:"b",title:"b",source:"magnet"},
  {id:"c",title:"c",source:"library"}];
""" + visible + """
const ids=value=>(source.value=value,visibleRows().map(row=>row.id).join(""));
console.log(["all","shared","library"].map(ids).join(","));
"""
    shown = subprocess.run(["node", "-"], input=script, text=True, check=True, timeout=30,
                           capture_output=True).stdout.strip()
    assert shown == "abc,ab,c"


def test_finished_magnet_keeps_its_name_after_restart_and_says_when_the_file_is_gone(tmp_path):
    """#9122: like an upload, a row is named and never says ready without its bytes."""
    payload = b"moviebytes"
    digests = ("1" * 40, "2" * 40)

    class Done:
        def capabilities(self):
            return {"magnet": True, "youtube": True}

        def acquire(self, source, directory, stage, progress, cancelled):
            path = directory / "Holiday Film.mp4"
            path.write_bytes(payload)
            return path

    def jobs():
        return link_acquisition.LinkJobs(tmp_path / "links", Done(), lambda *_: None, lambda _o: True)

    server = SimpleNamespace(link_jobs=jobs())
    links = server.link_jobs
    try:
        idents = [links.submit("owner", "magnet:?xt=urn:btih:" + digest, "request-000" + digest[0])
                  for digest in digests]
        deadline = time.monotonic() + 5
        while ({row["stage"] for row in links.snapshot()} != {"ready"}
               and time.monotonic() < deadline):
            time.sleep(0.02)
        links.close()
        while links._journal is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        server.link_jobs = links = jobs()
        (tmp_path / "links" / idents[1] / "Holiday Film.mp4").unlink()

        rows = {row["id"]: row for row in portal_pool._magnet_rows(server)}
        kept, lost = (rows["magnet-" + ident] for ident in idents)
        assert (kept["title"], kept["size"], kept["state"]) == ("Holiday Film.mp4", len(payload), "ready")
        assert (lost["state"], lost["note"]) == ("gone", "No longer stored on this computer")
        assert str(tmp_path) not in json.dumps(list(rows.values()))
        saved = (tmp_path / "links" / "acquisition-journal.json").read_text()
        assert "Holiday" not in saved

        # A background prefetch stays unlisted after a restart: nobody asked for it.
        ident = links.submit_speculative("owner", "magnet:?xt=urn:btih:" + "3" * 40, 1024)
        deadline = time.monotonic() + 5
        while ({row["id"]: row["stage"] for row in links.snapshot()}[ident] != "ready"
               and time.monotonic() < deadline):
            time.sleep(0.02)
        links.close()
        while links._journal is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        server.link_jobs = links = jobs()
        assert ident in {row["id"] for row in links.snapshot()}
        assert "magnet-" + ident not in {row["id"] for row in portal_pool._magnet_rows(server)}
    finally:
        server.link_jobs.close()


def test_finished_magnets_stay_listed_after_their_receipts_are_evicted(tmp_path, monkeypatch):
    """#9122: like uploads, a finished magnet does not vanish because newer jobs came."""
    monkeypatch.setattr(link_acquisition, "MAX_RECORDS", 2)

    class Done:
        def capabilities(self):
            return {"magnet": True, "youtube": True}

        def acquire(self, source, directory, stage, progress, cancelled):
            path = directory / f"Film {source.identity[0]}.mp4"
            path.write_bytes(b"moviebytes")
            return path

    def jobs():
        return link_acquisition.LinkJobs(tmp_path / "links", Done(), lambda *_: None, lambda _o: True)

    def add(links, link, request):
        ident = links.submit("owner", link, request)
        deadline = time.monotonic() + 5
        while (next(r for r in links.snapshot() if r["id"] == ident)["stage"] != "ready"
               and time.monotonic() < deadline):
            time.sleep(0.02)
        return ident

    def reopen(links):
        links.close()
        deadline = time.monotonic() + 5
        while links._journal is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        return jobs()

    def titles():
        return [(row["title"], row["state"]) for row in portal_pool._magnet_rows(server)]

    server = SimpleNamespace(link_jobs=jobs())
    try:
        first = add(server.link_jobs, "magnet:?xt=urn:btih:" + "1" * 40, "request-0001")
        add(server.link_jobs, "magnet:?xt=urn:btih:" + "2" * 40, "request-0002")
        add(server.link_jobs, "https://youtu.be/abcdefghijk", "request-0003")
        add(server.link_jobs, "magnet:?xt=urn:btih:" + "4" * 40, "request-0004")
        expected = [("Film 1.mp4", "ready"), ("Film 2.mp4", "ready"), ("Film 4.mp4", "ready")]
        assert titles() == expected
        assert first not in {row["id"] for row in server.link_jobs.snapshot()}  # guests see no more

        server.link_jobs = reopen(server.link_jobs)
        assert titles() == expected
        journal = tmp_path / "links" / "acquisition-journal.json"
        saved = journal.read_text()
        assert "Film" not in saved and str(tmp_path) not in saved

        (tmp_path / "links" / first / "Film 1.mp4").unlink()
        assert titles() == expected[1:]  # no name is left to show for an evicted, deleted file

        # A damaged history costs only those rows, never the download service.
        server.link_jobs.close()
        data = json.loads(journal.read_text())
        data["history"] = [None, {"id": "../x"}]
        journal.write_text(json.dumps(data))
        server.link_jobs = jobs()
        assert server.link_jobs.storage_available() and titles() == [("Film 4.mp4", "ready")]

        # The fullest journal still reloads within its byte limit.
        journal_log = server.link_jobs._journal
        journal_log.history = [{"id": f"{n:024x}", "identity": f"{n:040x}",
                                "size": link_acquisition.MAX_BYTES, "home": f"{n:024x}"}
                               for n in range(link_acquisition.MAX_CACHE_DIRECTORIES)]
        assert server.link_jobs._save()
        assert journal.stat().st_size + 24 * 1024 < link_acquisition.JOURNAL_BYTES
        server.link_jobs = reopen(server.link_jobs)
        assert len(server.link_jobs._journal.history) == link_acquisition.MAX_CACHE_DIRECTORIES
    finally:
        server.link_jobs.close()
