import hashlib
import os
from pathlib import Path
import sqlite3

import pytest

from media_catalogue import MediaCatalogue, MediaRecord


def record(state="receiving", digest=None, length=4, display_name="film.mkv",
           location_key="loc:1"):
    return MediaRecord("media:1", digest or hashlib.sha256(b"data").hexdigest(),
                       length, display_name, state, location_key)


def test_explicit_private_bootstrap_and_reopen(tmp_path):
    path = tmp_path / "private" / "catalogue.sqlite3"
    catalogue = MediaCatalogue(path)
    with pytest.raises(sqlite3.OperationalError):
        catalogue.get("media:1")
    catalogue.create()
    assert catalogue.get("media:1") is None
    with pytest.raises(FileExistsError):
        catalogue.create()
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


def test_receiving_record_is_not_complete_until_observed_identity_matches(tmp_path):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    catalogue.put(record())
    with pytest.raises(ValueError, match="does not match"):
        catalogue.complete("media:1", hashlib.sha256(b"evil").hexdigest(), 4)
    assert catalogue.get("media:1").state == "receiving"
    catalogue.complete("media:1", hashlib.sha256(b"data").hexdigest(), 4)
    assert catalogue.get("media:1").state == "verified"
    with pytest.raises(ValueError, match="return to receiving"):
        catalogue.put(record())


@pytest.mark.parametrize("bad", [
    record(display_name="../private"),
    record(location_key="bad/path"),
    record(state="done"),
    record(length=True),
])
def test_strict_metadata_validation(tmp_path, bad):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    with pytest.raises(ValueError):
        catalogue.put(bad)


def test_media_id_cannot_be_rebound_to_different_digest(tmp_path):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    catalogue.put(record())
    with pytest.raises(ValueError, match="another identity"):
        catalogue.put(record(digest=hashlib.sha256(b"else").hexdigest()))


def test_media_id_cannot_be_rebound_to_another_name_length_or_location(tmp_path):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    catalogue.put(record())
    for changed in (record(display_name="renamed.mkv"), record(length=5),
                    record(location_key="loc:2")):
        with pytest.raises(ValueError, match="another identity"):
            catalogue.put(changed)


def test_records_can_be_listed_by_state_in_stable_order(tmp_path):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    catalogue.put(record(state="published"))
    catalogue.put(MediaRecord("media:2", hashlib.sha256(b"other").hexdigest(),
                              5, "other.mp4", "receiving", "loc:2"))

    assert [item.media_id for item in catalogue.list()] == ["media:1", "media:2"]
    assert [item.media_id for item in catalogue.list(state="published")] == ["media:1"]
    with pytest.raises(ValueError, match="invalid media state"):
        catalogue.list(state="complete")


def test_digest_file_streams_and_returns_length(tmp_path):
    path = tmp_path / "payload"
    path.write_bytes(b"x" * (3 * 1024 * 1024 + 7))
    digest, length = MediaCatalogue.digest_file(path)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert length == path.stat().st_size


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privilege on Windows")
def test_digest_file_refuses_symlinks(tmp_path):
    real = tmp_path / "real.bin"
    real.write_bytes(b"data")
    link = tmp_path / "link.bin"
    link.symlink_to(real)
    with pytest.raises(OSError):
        MediaCatalogue.digest_file(link)


def test_reopen_with_an_unsupported_schema_fails_closed(tmp_path):
    """An older reader must never reset or write a newer schema (#1328)."""
    path = tmp_path / "catalogue.sqlite3"
    catalogue = MediaCatalogue(path)
    catalogue.create()
    catalogue.put(record())
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")

    reopened = MediaCatalogue(path)
    with pytest.raises(ValueError, match="unsupported"):
        reopened.get("media:1")
    with pytest.raises(ValueError, match="unsupported"):
        reopened.put(record(state="verified"))

    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99
        assert db.execute(
            "SELECT state FROM media WHERE media_id='media:1'").fetchone()[0] == "receiving"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privilege on Windows")
def test_symlinked_database_is_refused(tmp_path):
    """The catalogue never follows a symlink to another file (#1328)."""
    real = tmp_path / "real.sqlite3"
    MediaCatalogue(real).create()
    link = tmp_path / "link.sqlite3"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        MediaCatalogue(link).get("media:1")


def test_complete_rejects_an_unknown_media_id(tmp_path):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    with pytest.raises(ValueError, match="unknown media id"):
        catalogue.complete("media:2", hashlib.sha256(b"data").hexdigest(), 4)


def test_invalid_media_ids_are_rejected_on_read_and_write(tmp_path):
    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    with pytest.raises(ValueError, match="invalid media id"):
        catalogue.get("../escape")
    with pytest.raises(ValueError, match="invalid media id"):
        catalogue.put(MediaRecord("../escape", hashlib.sha256(b"data").hexdigest(), 4,
                                  "film.mkv", "receiving", "loc:1"))


def test_corrupt_stored_row_is_rejected_on_read(tmp_path):
    """A row that bypassed validation is never served as a valid record (#1328)."""
    path = tmp_path / "catalogue.sqlite3"
    catalogue = MediaCatalogue(path)
    catalogue.create()
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO media VALUES ('media:1', 'not-a-digest', 4, 'film.mkv', "
                   "'receiving', 'loc:1')")
    with pytest.raises(ValueError, match="invalid media digest"):
        catalogue.get("media:1")


def test_concurrent_writers_wait_for_a_slow_commit_instead_of_failing(tmp_path):
    """Three uploads completing together must not see 'database is locked' (#2142)."""
    import threading

    catalogue = MediaCatalogue(tmp_path / "catalogue.sqlite3")
    catalogue.create()
    holder = sqlite3.connect(catalogue.path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")  # a writer mid-commit

    def release():
        holder.execute("COMMIT")
        holder.close()

    threading.Timer(0.6, release).start()
    row = record()
    catalogue.put(row)  # waited out the 0.6 s hold; the old 0.25 s timeout raised
    assert catalogue.get(row.media_id) == row


def test_every_catalogue_call_releases_its_file_handle(tmp_path):
    """Windows cannot delete a database a connection still holds open (#2142).

    ``with sqlite3.connect()`` only commits; it never closes. Opening the catalogue by
    URI and then replacing it proves no connection survived each call."""
    path = tmp_path / "catalogue.sqlite3"
    catalogue = MediaCatalogue(path)
    catalogue.create()
    row = record()
    catalogue.put(row)
    assert catalogue.get(row.media_id) == row
    catalogue.list(state=row.state)
    opened = []
    real = sqlite3.connect

    def spy(*args, **kwargs):
        connection = real(*args, **kwargs)
        opened.append(connection)
        return connection

    import pytest as _pytest
    with _pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", spy)
        catalogue.put(row)
        catalogue.get(row.media_id)
        catalogue.list(state=row.state)
    assert opened
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")  # closed connections refuse work


def test_digest_file_opens_in_binary_mode_for_windows(tmp_path, monkeypatch):
    # Windows text mode drops CR and stops at 0x1A, breaking upload finalize (#2400).
    native = getattr(os, "O_BINARY", None)
    binary = native if native is not None else 0x8000
    payload = b"a\r\nb\x1ac"
    path = tmp_path / "clip.bin"
    path.write_bytes(payload)
    seen = []
    real_open = os.open

    def spy(p, flags, *args, **kwargs):
        seen.append((p, flags))
        # Only strip the synthetic flag on hosts that do not provide O_BINARY.
        return real_open(p, flags if native is not None else flags & ~binary,
                         *args, **kwargs)

    # os is a shared module; never expose pytest's cleanup to this spy.
    with monkeypatch.context() as patch:
        patch.setattr(os, "O_BINARY", binary, raising=False)
        patch.setattr(os, "open", spy)
        result = MediaCatalogue.digest_file(path)
    assert result == (hashlib.sha256(payload).hexdigest(), len(payload))
    assert len(seen) == 1 and Path(seen[0][0]) == path and seen[0][1] & binary


def test_every_catalogue_connection_uses_the_shared_background_budget(tmp_path, monkeypatch):
    import sqlite_busy

    budgets, raw = [], []
    real_bounded, real_connect = sqlite_busy.connect_bounded, sqlite3.connect

    def bounded(database, budget="background", **kwargs):
        budgets.append(budget)
        return real_bounded(database, budget, **kwargs)

    def connect(*args, **kwargs):
        raw.append(args)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite_busy, "connect_bounded", bounded)
    monkeypatch.setattr(sqlite3, "connect", connect)
    catalogue = MediaCatalogue(tmp_path / "private" / "catalogue.sqlite3")
    catalogue.create()
    assert catalogue.get("media:1") is None
    # create and get each open one connection, both through the helper.
    assert budgets == ["background"] * 2
    assert len(raw) == len(budgets)
