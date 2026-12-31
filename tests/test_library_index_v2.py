"""#408: indexer v2 with changelog; #366 quick_hash; media name parsing."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import fingerprint
import library_folders as lf
import library_index_v2 as li
import media_names


def make(tmp_path, clock=None, probe=None, busy=None):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    folder = lf.LibraryFolder("f_1", str(lib), "Films")
    kwargs = {"probe": probe or (lambda p: {})}
    if clock:
        kwargs["clock"] = clock
    if busy:
        kwargs["busy"] = busy
    idx = li.LibraryIndexer(tmp_path / "db.sqlite3", **kwargs)
    idx.set_folders([folder])
    return idx, folder, lib


def test_add_modify_delete_produce_ordered_changelog(tmp_path):
    idx, folder, lib = make(tmp_path)
    (lib / "Paddington 2 (2017).mkv").write_bytes(b"a" * 100)
    (lib / "song.mp3").write_bytes(b"b" * 100)
    idx.scan_all()
    _origin, epoch, seq = idx.generation()
    changes = idx.changes_since(epoch, 0)
    assert [c["op"] for c in changes] == ["upsert", "upsert"] and seq == 2
    movie = next(c["entry"] for c in changes if c["entry"]["kind"] == "video")
    assert movie["title"] == "Paddington 2" and movie["year"] == 2017
    (lib / "song.mp3").write_bytes(b"c" * 120)     # modified -> new key
    (lib / "Paddington 2 (2017).mkv").unlink()      # deleted
    idx.scan_all()
    ops = [(c["op"]) for c in idx.changes_since(epoch, seq)]
    assert sorted(ops) == ["delete", "delete", "upsert"]
    assert idx.count() == 1


def test_scan_captures_same_file_identity_as_post_hash_stat(tmp_path):
    idx, _folder, lib = make(tmp_path)
    media = lib / "identity.mkv"
    media.write_bytes(b"stable media bytes")
    try:
        found, complete = idx._walk(lib)
        assert complete and len(found) == 1
        rel, observed = found[0]
        current = media.stat()
        assert rel == "identity.mkv"
        assert (observed.st_dev, observed.st_ino, observed.st_size,
                observed.st_mtime_ns, observed.st_ctime_ns) == (
                    current.st_dev, current.st_ino, current.st_size,
                    current.st_mtime_ns, current.st_ctime_ns)
        assert idx.scan_all()["added"] == 1
        key = fingerprint.quick_hash(media)
        assert idx.resolve_path(key) == media.resolve()
        assert idx.scan_all()["skipped"] == 1
    finally:
        idx._conn.close()


def test_unchanged_files_are_not_rehashed(tmp_path, monkeypatch):
    idx, _f, lib = make(tmp_path)
    (lib / "a.mkv").write_bytes(b"x" * 50)
    idx.scan_all()
    calls = []
    real = fingerprint.quick_hash
    monkeypatch.setattr(fingerprint, "quick_hash", lambda p: (calls.append(p), real(p))[1])
    result = idx.scan_all()
    assert calls == [] and result["skipped"] == 1


@pytest.mark.parametrize("old_id", ["f_0", "f_9"])    # sorts before, then after, the folder in use
def test_titles_left_by_a_folder_no_longer_configured_never_hide_the_current_one(tmp_path, old_id):
    idx, folder, lib = make(tmp_path)
    (lib / "a.mkv").write_bytes(b"x" * 50)
    idx.set_folders([lf.LibraryFolder(old_id, str(lib), "Films")])
    idx.scan_all()
    idx._conn.close()
    after = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})    # restarted with another id
    after.set_folders([folder])
    after.scan_all()
    assert after.entry(fingerprint.quick_hash(lib / "a.mkv"))["folder_id"] == folder.id
    after._conn.close()


def test_identical_files_in_two_configured_folders_still_keep_the_lowest_path(tmp_path):
    idx, folder, lib = make(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    for place in (lib, other):
        (place / "a.mkv").write_bytes(b"x" * 50)
    idx.set_folders([folder, lf.LibraryFolder("f_2", str(other), "Other")])
    idx.scan_all()
    idx.scan_all()
    assert idx.count() == 1
    assert idx.entry(fingerprint.quick_hash(lib / "a.mkv"))["folder_id"] == "f_1"
    idx._conn.close()


def test_stale_epoch_and_compacted_history_raise(tmp_path):
    idx, _f, lib = make(tmp_path)
    (lib / "a.mkv").write_bytes(b"x" * 50)
    idx.scan_all()
    with pytest.raises(li.StaleGeneration):
        idx.changes_since("wrong-epoch", 0)
    idx._set_meta("oldest_seq", "5")
    _o, epoch, _s = idx.generation()
    with pytest.raises(li.StaleGeneration):
        idx.changes_since(epoch, 2)


def test_missing_folder_deletes_only_after_24_hours(tmp_path):
    now = [1000.0]
    idx, folder, lib = make(tmp_path, clock=lambda: now[0])
    (lib / "a.mkv").write_bytes(b"x" * 50)
    idx.scan_all()
    os.rename(lib / "a.mkv", tmp_path / "a.mkv")
    lib.rmdir()
    idx.scan_all()
    assert idx.count() == 1                     # unplugged drive: keep entries
    now[0] += li.MISSING_GRACE_SECONDS + 1
    idx.scan_all()
    assert idx.count() == 0


def test_write_and_changelog_are_atomic(tmp_path):
    idx, folder, lib = make(tmp_path)
    (lib / "a.mkv").write_bytes(b"x" * 50)
    entry = li.build_entry(folder, "a.mkv", (lib / "a.mkv").stat(), "qh:test", {})

    class Failing:
        """Connection proxy whose entry insert fails after the changelog row."""
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, *args):
            if sql.lstrip().startswith("INSERT OR REPLACE INTO entries"):
                raise RuntimeError("disk full")
            return self._inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    real = idx._conn
    idx._conn = Failing(real)
    with pytest.raises(RuntimeError):
        idx._upsert(entry, None)
    idx._conn = real
    idx._conn.commit()
    assert idx.generation()[2] == 0 and idx.count() == 0   # neither persisted


def test_busy_pauses_scanning_and_stop_is_prompt(tmp_path):
    gate = threading.Event()
    idx, _f, lib = make(tmp_path, busy=lambda: not gate.is_set())
    (lib / "a.mkv").write_bytes(b"x" * 50)
    idx.start()
    assert idx.count() == 0
    gate.set()
    for _ in range(100):
        if idx.count():
            break
        idx._stop.wait(0.1)
    idx.stop(5)
    assert idx.count() == 1 and not idx._thread.is_alive()


def test_snapshot_pages_cover_everything_once(tmp_path):
    idx, _f, lib = make(tmp_path)
    for i in range(7):
        (lib / f"t{i}.mp3").write_bytes(bytes([i]) * (30 + i))
    idx.scan_all()
    seen, cursor = [], None
    while True:
        items, cursor, _gen = idx.snapshot_page(cursor, limit=3)
        seen += [i["content_key"] for i in items]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 7


def test_quick_hash_identity(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    a.write_bytes(b"hello world")
    b.write_bytes(b"hello world")
    c.write_bytes(b"hello worle")
    assert fingerprint.quick_hash(a) == fingerprint.quick_hash(b) != fingerprint.quick_hash(c)
    big, big2 = tmp_path / "big", tmp_path / "big2"
    data = bytearray(os.urandom(13 * 1024 * 1024))
    big.write_bytes(bytes(data))
    data[len(data) // 2] ^= 0xFF                 # middle chunk differs
    big2.write_bytes(bytes(data))
    assert fingerprint.quick_hash(big) != fingerprint.quick_hash(big2)


@pytest.mark.parametrize("name,parent,expected", [
    ("Show.Name.S01E02.1080p.mkv", "", ("Show Name", 1, 2)),
    ("show 1x05.mkv", "", ("show", 1, 5)),
    ("The Office S03E10E11.mkv", "", ("The Office", 3, 10)),
    ("03 - The Fog.mkv", "Season 2", ("", 2, 3)),
    ("Episode 4.mp4", "Season 1", ("", 1, 4)),
    ("Paddington 2 (2017).mkv", "", None),
    ("Dancing Queen.mp3", "ABBA", None),
])
def test_parse_episode(name, parent, expected):
    assert media_names.parse_episode(name, parent) == expected


def test_parse_year_and_title():
    assert media_names.parse_year("Paddington 2 (2017).mkv") == 2017
    assert media_names.parse_year("2001 A Space Odyssey 1968.mkv") == 1968
    assert media_names.parse_year("noyear.mkv") is None
    assert media_names.clean_title("Movie.Name.2019.1080p.BluRay.x264.mkv") == "Movie Name"


@pytest.mark.parametrize("key", ["\ud800", "a\x00b", "x" * 100000, "", b"k", None, 7])
def test_hostile_keys_resolve_to_none_never_raise(tmp_path, key):
    idx, _f, lib = make(tmp_path)
    (lib / "a.mkv").write_bytes(b"x" * 50)
    idx.scan_all()
    assert idx.entry(key) is None
    assert idx.resolve_path(key) is None
    assert idx.revalidate(key) is None


@pytest.mark.parametrize("rel", ["a\x00b", "../outside.mkv", "/etc/passwd", ""])
def test_hostile_stored_rel_path_is_not_resolved(tmp_path, rel):
    idx, _f, lib = make(tmp_path)
    (lib / "a.mkv").write_bytes(b"x" * 50)
    (tmp_path / "outside.mkv").write_bytes(b"y" * 50)
    idx.scan_all()
    key = idx._conn.execute("SELECT content_key FROM entries").fetchone()[0]
    assert idx.resolve_path(key) == (lib / "a.mkv").resolve()
    idx._conn.execute("UPDATE entries SET rel_path=? WHERE content_key=?", (rel, key))
    assert idx.resolve_path(key) is None
    assert idx.revalidate(key) is None


@pytest.mark.parametrize("synthetic", [False, True])
def test_non_utf8_filename_is_skipped_without_aborting_the_scan(tmp_path, monkeypatch, synthetic):
    idx, _f, lib = make(tmp_path)
    first, last = lib / "a.mkv", lib / "z.mkv"
    first.write_bytes(b"x" * 10)
    last.write_bytes(b"z" * 10)
    malformed = "bad\udcff.mkv"
    # Windows byte paths are UTF-8/surrogatepass, not POSIX surrogateescape.
    # Keep native enumeration for valid files and inject the malformed name
    # at the discovery boundary when the filesystem cannot represent it.
    native = False
    if not synthetic and os.name != "nt":
        try:
            (lib / malformed).write_bytes(b"y" * 10)
            native = True
        except (OSError, UnicodeError):
            pass
    if not native:
        placeholder = lib / "bad-é.mkv"
        placeholder.write_bytes(b"y" * 10)
        walk = idx._walk

        def discovered(root):
            found, complete = walk(root)
            assert complete and sum(rel == placeholder.name for rel, _ in found) == 1
            return [(malformed if rel == placeholder.name else rel, info)
                    for rel, info in found], complete

        monkeypatch.setattr(idx, "_walk", discovered)

    result = idx.scan_all()
    assert result["added"] == 2 and result["skipped"] == 1 and idx.count() == 2
    first.unlink()
    again = idx.scan_all()
    assert again["removed"] == 1 and idx.count() == 1
    assert again["added"] == 0 and again["skipped"] == 2


def test_technical_facts_persist_without_duration_and_backfill_once(tmp_path, monkeypatch):
    calls = []

    def probe(path):
        calls.append(path)
        return {"format": {"size": "50", "filename": "/private/path"},
                "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 1920}]}

    idx, folder, lib = make(tmp_path, probe=probe)
    (lib / "sample.mkv").write_bytes(b"x" * 50)
    idx.scan_all()
    key = fingerprint.quick_hash(lib / "sample.mkv")
    expected = {"size": 50, "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 1920}]}
    assert idx.technical_facts(key) == expected
    assert "technical_facts" not in idx.entry(key)
    idx.scan_all()
    assert len(calls) == 1
    idx._conn.execute("UPDATE entries SET technical_facts=NULL")
    idx._conn.commit()
    before = idx.generation()
    idx._conn.close()
    idx, folder, lib = make(tmp_path, probe=probe)

    def no_hash(_):
        pytest.fail("unchanged file must not be rehashed")

    monkeypatch.setattr(fingerprint, "quick_hash", no_hash)
    idx.scan_all()
    assert idx.technical_facts(key) == expected
    assert idx.generation() == before
    idx.scan_all()
    assert len(calls) == 2
    (lib / "sample.mkv").unlink()
    idx.scan_all()
    assert idx.technical_facts(key) == {}


def test_changed_during_probe_does_not_publish_evidence(tmp_path):
    def probe(path):
        path.write_bytes(b"modified")
        return {"format": {"size": "50"}}

    idx, _folder, lib = make(tmp_path, probe=probe)
    (lib / "sample.mkv").write_bytes(b"x" * 50)
    idx.scan_all()
    assert idx.count() == 0


def test_walk_never_revisits_a_directory_that_re_enters_an_ancestor(tmp_path, monkeypatch):
    """A bind mount (or reparse point) can show an ancestor again as a real dir.

    Creating one needs root, so the re-entrant entry is faked: ``b/back``
    resolves to ``b`` itself (same ``st_dev``/``st_ino``, exactly what a bind
    mount reports). Without the guard the walk pushes ``back`` forever; the
    call budget turns that regression into a fast failure, not a hang.
    """
    idx, _folder, lib = make(tmp_path)
    b_dir = lib / "b"
    b_dir.mkdir()
    (b_dir / "clip.mkv").write_bytes(b"x" * 32)
    back = b_dir / "back"
    calls: list[str] = []

    class Entry:
        def __init__(self, path, directory):
            self.path, self.name, self._dir = str(path), Path(path).name, directory

        def is_symlink(self):
            return False

        def is_dir(self, follow_symlinks=False):
            return self._dir

        def is_file(self, follow_symlinks=False):
            return not self._dir

    real_scandir, real_stat = os.scandir, os.stat

    class Listing:
        def __init__(self, directory):
            self.entries = list(real_scandir(directory))
            if Path(directory) == b_dir:
                self.entries.append(Entry(back, True))

        def __enter__(self):
            return iter(self.entries)

        def __exit__(self, *exc):
            return False

    def fake_scandir(directory):
        calls.append(str(directory))
        if len(calls) > 12:
            raise AssertionError(f"walk revisited directories: {calls}")
        return Listing(b_dir if Path(directory) == back else directory)

    def fake_stat(path, *args, **kwargs):
        return real_stat(b_dir if Path(str(path)) == back else path, *args, **kwargs)

    monkeypatch.setattr(li, "os", types.SimpleNamespace(
        scandir=fake_scandir, stat=fake_stat, path=os.path, sep=os.sep))
    try:
        found, complete = idx._walk(lib)
    finally:
        idx._conn.close()
    assert complete is True
    assert [rel for rel, _ in found] == ["b/clip.mkv"]
    assert str(back) not in calls, calls      # deduped, never scanned
    assert sorted(calls) == sorted([str(lib), str(b_dir)]), calls


def test_first_scan_commits_in_batches_not_once_per_file(tmp_path):
    """#5966: each commit is a disk sync; a first scan must not pay one per file."""
    idx, folder, lib = make(tmp_path)
    for i in range(30):
        (lib / f"Track {i}.mp3").write_bytes(b"x" * (10 + i))
    commits: list[str] = []
    idx._conn.set_trace_callback(lambda sql: commits.append(sql) if sql == "COMMIT" else None)
    assert idx.scan_all()["added"] == 30
    assert len(commits) <= 3
    assert idx.count() == 30
    _origin, epoch, seq = idx.generation()
    assert seq == 30 and len(idx.changes_since(epoch, 0)) == 30


def test_a_stopped_scan_still_commits_what_it_indexed(tmp_path):
    idx, folder, lib = make(tmp_path)
    for i in range(5):
        (lib / f"Track {i}.mp3").write_bytes(b"x" * (10 + i))
    seen = []

    def probe(path):
        seen.append(path)
        if len(seen) == 3:
            idx._stop.set()
        return {}
    idx.probe = probe
    idx.scan_all()
    assert idx._conn.in_transaction is False
    assert idx.count() >= 3


def test_database_open_uses_the_shared_bounded_connection_helper(tmp_path, monkeypatch):
    import sqlite_busy

    seen = []
    real = sqlite_busy.connect_bounded

    def spy(database, budget="background", **kwargs):
        seen.append((budget, kwargs.get("check_same_thread")))
        return real(database, budget, **kwargs)

    monkeypatch.setattr(sqlite_busy, "connect_bounded", spy)
    connection = li._open(tmp_path / "idx" / "library.db")
    try:
        assert seen == [("background", False)]
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        connection.close()
