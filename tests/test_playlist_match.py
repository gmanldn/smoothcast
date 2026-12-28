"""Opening a playlist file against the shared library: matching, refusals and the route (#8199)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf
import library_index_v2 as li
import mesh_library
import playlist_match
import replica_store as rs
from test_room_conformance import RoomHarness

FILES = [
    "ABBA/Arrival/01 Dancing Queen.mp3", "ABBA/Arrival/02 Fernando.mp3", "ABBA/Gold/01 Dancing Queen.mp3",
    "Queen/A Night at the Opera/Bohemian Rhapsody.mp3", "Films/Alien (1979).mkv", "Ünïcode/Café del Mar.mp3",
    "notes.txt",
]


@pytest.fixture
def world(tmp_path):
    shared, private = tmp_path / "Media", tmp_path / "Private"
    for rel in FILES:
        target = shared / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(rel.encode() * 20)
    private.mkdir()
    (private / "Secret Song.mp3").write_bytes(b"s" * 200)
    idx = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    idx.set_folders([lf.LibraryFolder("f_1", str(shared), "Media", "auto", True),
                     lf.LibraryFolder("f_2", str(private), "Private", "auto", False)])
    idx.scan_all()
    return mesh_library.MeshLibrary(idx, store=rs.ReplicaStore(tmp_path / "r.sqlite3"))


def rels(world, result):
    conn = world.indexer._conn
    return [conn.execute("SELECT rel_path FROM entries WHERE content_key=?", (i["id"],)).fetchone()[0]
            for i in result["items"]]


M3U = """#EXTM3U
#EXTINF:231,ABBA - Dancing Queen
C:\\Users\\Ann\\Music\\ABBA\\Gold\\01 Dancing Queen.mp3
#EXTINF:354,Queen - Bohemian Rhapsody
/home/ann/Music/Queen/A Night at the Opera/Bohemian Rhapsody.mp3
../Music/ABBA/Arrival/02 Fernando.mp3
file:///srv/media/Films/Alien%20(1979).mkv
Missing Track.mp3
https://radio.example.invalid/stream.mp3
Secret Song.mp3
"""


def test_m3u_matches_by_name_and_folders_in_playlist_order(world):
    result = world.playlist(M3U, "m3u")
    assert result["ok"] and result["format"] == "m3u"
    assert rels(world, result) == [
        "ABBA/Gold/01 Dancing Queen.mp3",                       # the Gold copy, not Arrival's: folders agree
        "Queen/A Night at the Opera/Bohemian Rhapsody.mp3",
        "Films/Alien (1979).mkv",                                # file:// with percent-encoding
    ]
    assert result["missing"] == [
        {"name": "02 Fernando.mp3", "reason": playlist_match.REFUSED},         # path traversal is refused
        {"name": "stream.mp3", "reason": playlist_match.NETWORK},
        {"name": "Missing Track.mp3", "reason": playlist_match.NOT_FOUND},
        {"name": "Secret Song.mp3", "reason": playlist_match.NOT_FOUND},       # unshared folders are never matched
    ]
    assert result["entries"] == 7 and result["missing_count"] == 4 and result["truncated"] is False
    for item in result["items"]:
        assert item["copies"] == [{"origin": "local", "online": True}]


def test_pls_and_xspf_and_case_and_accents(world):
    pls = "[playlist]\nFile1=music/abba/arrival/01 DANCING QUEEN.MP3\nTitle1=x\nFile2=Café del Mar.mp3\nNumberOfEntries=2\n"
    assert rels(world, world.playlist(pls, "pls")) == ["ABBA/Arrival/01 Dancing Queen.mp3", "Ünïcode/Café del Mar.mp3"]
    xspf = ('<?xml version="1.0"?><playlist xmlns="http://xspf.org/ns/0/"><trackList>'
            "<track><location>file:///m/ABBA/Arrival/02%20Fernando.mp3</location><title>F</title></track>"
            "</trackList></playlist>")
    found = world.playlist(xspf, "xspf")
    assert found["format"] == "xspf" and rels(world, found) == ["ABBA/Arrival/02 Fernando.mp3"]


def test_a_bare_name_that_exists_twice_takes_the_first_in_path_order_every_time(world):
    for _ in range(3):
        assert rels(world, world.playlist("01 Dancing Queen.mp3\n", "m3u")) == ["ABBA/Arrival/01 Dancing Queen.mp3"]
    twice = world.playlist("01 Dancing Queen.mp3\n01 Dancing Queen.mp3\n", "m3u")
    assert len(twice["items"]) == 2                              # a repeated line plays twice, as written


def test_documents_and_other_kinds_are_never_matched(world):
    result = world.playlist("notes.txt\n", "m3u")
    assert result["items"] == [] and result["missing"] == [{"name": "notes.txt", "reason": playlist_match.NOT_FOUND}]


@pytest.mark.parametrize("text,reason", [
    ("", "empty playlist"), ("   \n", "empty playlist"), (None, "empty playlist"), (7, "empty playlist"),
    ("x" * (256 * 1024 + 1), "playlist too large"),
    ("<playlist><trackList><track>", "malformed playlist"),
])
def test_unreadable_playlists_are_refused_with_a_reason(world, text, reason):
    result = world.playlist(text, "xspf" if isinstance(text, str) and text.startswith("<") else "m3u")
    assert result["ok"] is False and result["reason"] == reason and result["items"] == []


def test_hostile_entries_change_nothing_and_leak_nothing(world, tmp_path):
    text = "\n".join(["x' OR 1=1 --.mp3", "%' ESCAPE.mp3", "..\\..\\Windows\\win.ini", "/etc/passwd",
                      "javascript:alert(1)", "smb://nas/share/a.mp3", "a\x00b.mp3", "L" * 3000 + ".mp3"])
    result = world.playlist(text, "m3u")
    assert result["items"] == [] and result["missing_count"] == 8
    blob = json.dumps(world.playlist(M3U, "m3u"))
    assert str(tmp_path) not in blob and "folder_id" not in blob and "rel_path" not in blob
    assert world.indexer._conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == len(FILES)   # one per indexed file, private included below
    assert all(len(m["name"]) <= 120 for m in result["missing"])


def test_long_playlists_are_capped_and_say_so(world):
    many = "\n".join(["01 Dancing Queen.mp3"] * 700 + ["Nope.mp3"] * 400)
    result = world.playlist(many, "m3u")
    assert len(result["items"]) == playlist_match.MAX_ITEMS and result["truncated"] is True
    assert len(result["missing"]) == playlist_match.MAX_MISSING and result["missing_count"] == 300
    assert result["entries"] == 1000


def test_a_room_with_nothing_shared_matches_nothing(tmp_path):
    idx = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    library = mesh_library.MeshLibrary(idx, store=rs.ReplicaStore(tmp_path / "r.sqlite3"))
    result = library.playlist("a.mp3\n", "m3u")
    assert result["items"] == [] and result["missing"] == [{"name": "a.mp3", "reason": playlist_match.NOT_FOUND}]


def test_route_needs_a_session_and_csrf_and_gives_plain_errors(world):
    harness = RoomHarness(count=1)
    try:
        harness.server.library_browser = world
        status, _, _ = harness.request("POST", "/api/find/playlist", {"text": M3U, "name": "mix.m3u"})
        assert status in (401, 403)
        guest = harness.login("Alice")

        def send(body):
            return harness.request("POST", "/api/find/playlist", body, cookie=guest.cookie, csrf=guest.csrf)

        status, data, _ = send({"text": M3U, "name": "mix.m3u"})
        assert status == 200 and len(data["items"]) == 3 and data["missing_count"] == 4 and "ok" not in data
        status, data, _ = send({"text": "hello there", "name": "notes.txt"})
        assert status == 400 and data["error"] == "That file is not an M3U, PLS or XSPF playlist."
        for bad in ({"text": ""}, {"text": 5}, {"name": "a.m3u"}, {"text": "a.mp3", "name": 3}, {"text": "a.mp3", "extra": 1}):
            status, data, _ = send(bad)
            assert status == 400 and "playlist" in data["error"], bad
        harness.server.library_browser = None
        status, data, _ = send({"text": M3U, "name": "mix.m3u"})
        assert status == 409 and "no shared library" in data["error"]
    finally:
        harness.close()
