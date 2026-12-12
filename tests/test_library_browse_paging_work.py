"""#6301: serving one page of a shared folder must not scan the whole folder."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf
import library_index_v2 as li
import mesh_library
import replica_store as rs


def _local(tmp_path, count):
    lib = tmp_path / "Music"
    lib.mkdir()
    idx = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    idx.set_folders([lf.LibraryFolder("f_1", str(lib), "Music", "audio", True)])
    cols = ("content_key", "folder_id", "rel_path", "kind", "title", "sort_title", "size", "mtime_ns",
            "updated_seq")
    idx._conn.executemany(
        f"INSERT INTO entries({','.join(cols)}) VALUES(?,?,?,?,?,?,?,?,?)",
        [(f"k{i}", "f_1", f"track{i:06d}.mp3", "music", f"t{i}", f"t{i:06d}", 1, 1, 1)
         for i in range(count)])
    idx._conn.commit()
    return mesh_library.MeshLibrary(idx, store=rs.ReplicaStore(tmp_path / "r.sqlite3")), idx._conn


def _replica(tmp_path, count):
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    store.touch_origin("study", "Study PC", 100.0)
    store.conn.execute("UPDATE origins SET state='fresh' WHERE origin_id='study'")
    store.conn.executemany(
        "INSERT INTO rentries(origin_id,content_key,kind,title,sort_title,folder_label,rel_path)"
        " VALUES(?,?,?,?,?,?,?)",
        [("study", f"k{i}", "music", f"t{i}", f"t{i:06d}", "Music", f"track{i:06d}.mp3")
         for i in range(count)])
    store.conn.commit()
    idx = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    return mesh_library.MeshLibrary(idx, store=store), store.conn


def _steps(conn, call):
    count = [0]

    def tick():
        count[0] += 1
        return 0
    conn.set_progress_handler(tick, 1)
    try:
        return call(), count[0]
    finally:
        conn.set_progress_handler(None, 0)


def _last_page_steps(build, tmp_path, origin, count):
    library, conn = build(tmp_path, count)
    cursor, seen, last = None, [], 0
    while True:
        page, steps = _steps(conn, lambda cursor=cursor: library.browse(origin, "Music", "", cursor, limit=100))
        seen += [item["title"] for item in page["items"]]
        cursor, last = page["next"], steps
        if not cursor:
            break
    assert seen == [f"t{i}" for i in range(count)]          # every entry once, in path order
    return last


@pytest.mark.parametrize("build,origin", [(_local, "local"), (_replica, "study")])
def test_last_page_work_does_not_grow_with_the_folder(tmp_path, build, origin):
    (tmp_path / "s").mkdir()
    (tmp_path / "l").mkdir()
    small = _last_page_steps(build, tmp_path / "s", origin, 1000)
    large = _last_page_steps(build, tmp_path / "l", origin, 8000)
    assert large < small * 2, f"last page work grew with the folder: {small} -> {large} VM steps"


def test_mixed_folder_pages_directories_then_files_exactly_once(tmp_path):
    library, conn = _local(tmp_path, 0)
    rows = [(f"d{i}-{j}", "f_1", f"dir{i:03d}/song{j}.mp3", "music", "t", "t", 1, 1, 1)
            for i in range(230) for j in range(2)]
    rows += [(f"f{i}", "f_1", f"file{i:03d}.mp3", "music", f"file{i:03d}", f"file{i:03d}", 1, 1, 1)
             for i in range(130)]
    conn.executemany("INSERT INTO entries(content_key,folder_id,rel_path,kind,title,sort_title,size,mtime_ns,"
                     "updated_seq) VALUES(?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    dirs, files, cursor, pages = [], [], None, 0
    while True:
        page = library.browse("local", "Music", "", cursor, limit=100)
        dirs += [d["name"] for d in page["dirs"]]
        files += [item["title"] for item in page["items"]]
        cursor, pages = page["next"], pages + 1
        if not cursor:
            break
    assert dirs == [f"dir{i:03d}" for i in range(230)] and files == [f"file{i:03d}" for i in range(130)]
    assert pages == 4                       # 100 + 100 dirs, 30 dirs + 70 files, 60 files
