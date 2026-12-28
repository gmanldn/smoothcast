"""An album's songs in playing order, ready to queue whole (#9935)."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_index_v2 as li
import search_engine


def library(tmp_path, rows):
    idx = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})
    for i, spec in enumerate(rows):
        entry = {c: None for c in li.ENTRY_COLUMNS}
        entry.update(content_key=f"qh:{i:032d}", folder_id="f_1", rel_path=f"{i}.mp3", kind="music",
                     size=1, mtime_ns=1, ino=str(i))
        entry.update(spec)
        entry["sort_title"] = entry["title"].casefold()
        idx._upsert(entry, None)
    return idx


def song(title, album, track=None, disc=None, artist="ABBA"):
    return {"title": title, "album": album, "track": track, "disc": disc, "artist": artist}


HOUSE = [
    song("Tiger", "Arrival", 9), song("Dancing Queen", "Arrival", 2), song("When I Kissed the Teacher", "Arrival", 1),
    song("Bonus Demo", "Arrival"), song("Arrival", "Arrival", 10),
    song("Waterloo", "Gold", 3), song("Dancing Queen", "Gold", 1),
    song("Overture", "The Wall", 1, 2, "Pink Floyd"), song("In the Flesh?", "The Wall", 1, 1, "Pink Floyd"),
    song("Mother", "The Wall", 6, 1, "Pink Floyd"), song("Hey You", "The Wall", 2, 2, "Pink Floyd"),
]


def songs(result):
    return next(g for g in result["groups"] if g["type"] == "songs")


def test_an_album_lists_in_track_order_with_untagged_songs_last(tmp_path):
    group = songs(library(tmp_path, HOUSE).search('album:"Arrival"'))
    assert group["album"] == "Arrival"
    assert [(i["track"], i["title"]) for i in group["items"]] == [
        (1, "When I Kissed the Teacher"), (2, "Dancing Queen"), (9, "Tiger"), (10, "Arrival"), (None, "Bonus Demo")]


def test_discs_come_before_tracks(tmp_path):
    group = songs(library(tmp_path, HOUSE).search('album:"The Wall"'))
    assert [(i["disc"], i["track"], i["title"]) for i in group["items"]] == [
        (1, 1, "In the Flesh?"), (1, 6, "Mother"), (2, 1, "Overture"), (2, 2, "Hey You")]


def test_songs_from_several_albums_are_not_presented_as_one(tmp_path):
    group = songs(library(tmp_path, HOUSE).search("dancing queen"))
    assert "album" not in group and {i["album"] for i in group["items"]} == {"Arrival", "Gold"}
    mixed = songs(library(tmp_path / "b", [song("Loose Single", None), song("Tiger", "Arrival", 9)]).search("kind:song"))
    assert "album" not in mixed


def test_track_order_is_total_for_missing_and_odd_values():
    items = [{"title": "b"}, {"title": "A", "track": None, "disc": None}, {"title": "z", "track": 2, "disc": 0},
             {"title": "y", "track": 1, "disc": 2}, {"title": "x", "track": 1}]
    assert [i["title"] for i in sorted(items, key=search_engine.track_order)] == ["x", "z", "A", "b", "y"]


def test_rows_from_an_older_computer_without_track_fields_still_group(tmp_path):
    rows = [{"content_key": "k2", "kind": "music", "title": "Two", "album": "Old", "artist": "A"},
            {"content_key": "k1", "kind": "music", "title": "One", "album": "Old", "artist": "A"}]
    group = next(g for g in search_engine.group(rows) if g["type"] == "songs")
    assert group["album"] == "Old" and [i["title"] for i in group["items"]] == ["One", "Two"]
    assert all(i["track"] is None and i["disc"] is None for i in group["items"])
