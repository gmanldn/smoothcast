"""Recently added: which rows qualify, their order and bounds, and the room route (#9329)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf
import library_index_v2 as li
import library_recent
import mesh_library
import replica_store as rs
from test_room_conformance import RoomHarness

NOW = 1_800_000_000.0
DAY = 86400.0
# name -> age in days (negative = in the future)
FILES = {
    "Alien (1979).mkv": 400, "New Film (2026).mkv": 2, "Bluey S01E02.mkv": 1, "Bluey S01E01.mkv": 1.5,
    "Song.mp3": 0.2, "Edge.mkv": 29.9, "Just outside.mkv": 30.1, "Tomorrow.mkv": -0.5,
    "Next week.mkv": -7, "holiday.jpg": 0.1, "notes.txt": 0.1,
}


@pytest.fixture
def world(tmp_path):
    shared, private = tmp_path / "Films", tmp_path / "Private"
    shared.mkdir()
    private.mkdir()
    for name, age in FILES.items():
        target = shared / name
        target.write_bytes(name.encode() * 20)
        os.utime(target, (NOW - age * DAY, NOW - age * DAY))
    secret = private / "Secret (2026).mkv"
    secret.write_bytes(b"s" * 100)
    os.utime(secret, (NOW - DAY, NOW - DAY))
    idx = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    idx.set_folders([lf.LibraryFolder("f_1", str(shared), "Films", "auto", True),
                     lf.LibraryFolder("f_2", str(private), "Private", "video", False)])
    idx.scan_all()
    return mesh_library.MeshLibrary(idx, store=rs.ReplicaStore(tmp_path / "r.sqlite3"))


def test_only_shared_playable_files_from_the_last_thirty_days_newest_first(world):
    result = world.recent(now=NOW)
    assert result["days"] == 30
    ages = [round((NOW - item["added"]) / DAY, 1) for item in result["items"]]
    assert ages == [-0.5, 0.2, 1.0, 1.5, 2.0, 29.9]          # old, just-outside, far-future and private are out
    kinds = {item["kind"] for item in result["items"]}
    assert kinds == {"video", "music"}                         # no photos or documents
    assert [item["title"] for item in result["items"]][1] == "Song"
    shows = [(i["show"], i["season"], i["episode"]) for i in result["items"] if i["show"]]
    assert shows == [("Bluey", 1, 2), ("Bluey", 1, 1)]
    for item in result["items"]:
        assert item["id"].startswith("qh:") and item["copies"] == [{"origin": "local", "online": True}]


def test_nothing_private_or_absolute_leaves_the_computer(world, tmp_path):
    blob = json.dumps(world.recent(now=NOW))
    assert "Secret" not in blob and str(tmp_path) not in blob and "folder_id" not in blob and "rel_path" not in blob


def test_bounds_and_hostile_arguments(world):
    conn = world.indexer._conn
    assert len(library_recent.rows(conn, ["f_1"], NOW, limit=2)) == 2
    assert len(library_recent.rows(conn, ["f_1"], NOW, limit=10**9)) == 6
    assert len(library_recent.rows(conn, ["f_1"], NOW, days=1, limit=50)) == 3      # future half-day, song, one episode
    assert len(library_recent.rows(conn, ["f_1"], NOW, days=10**9)) == 7            # capped at a year: 400 days stays out
    assert len(library_recent.rows(conn, ["f_1"], NOW, days="soon", limit=None)) == 6
    for bad_now in (0, -5, float("nan"), float("inf"), None, "now"):
        assert library_recent.rows(conn, ["f_1"], bad_now) == []
    assert library_recent.rows(conn, [], NOW) == []
    assert library_recent.rows(conn, ["f_9", "x' OR 1=1 --"], NOW) == []
    assert [r["title"] for r in library_recent.rows(conn, ["f_2"], NOW)] == ["Secret"]   # the caller chooses folders


def test_an_empty_or_unshared_library_answers_with_no_items(tmp_path):
    idx = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    library = mesh_library.MeshLibrary(idx, store=rs.ReplicaStore(tmp_path / "r.sqlite3"))
    assert library.recent(now=NOW) == {"days": 30, "items": []}


def test_route_needs_a_session_and_serves_guests(world, monkeypatch):
    monkeypatch.setattr(mesh_library.time, "time", lambda: NOW)
    harness = RoomHarness(count=1)
    try:
        harness.server.library_browser = world
        status, _, _ = harness.request("GET", "/api/libraries/recent")
        assert status in (401, 403)
        guest = harness.login("Alice")
        status, data, _ = harness.request("GET", "/api/libraries/recent", cookie=guest.cookie)
        assert status == 200 and data["days"] == 30 and len(data["items"]) == 6
        assert data["items"][1]["title"] == "Song" and "added" in data["items"][0]
        harness.server.library_browser = None
        status, data, _ = harness.request("GET", "/api/libraries/recent", cookie=guest.cookie)
        assert status == 200 and data == {"origins": []}       # library off: the existing empty answer
    finally:
        harness.close()
