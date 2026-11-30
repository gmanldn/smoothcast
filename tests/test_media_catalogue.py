import hashlib
import os

import pytest

from media_catalogue import MediaCatalogue, MediaRecord


def record(state="receiving", digest=None, length=4, display_name="film.mkv",
           location_key="loc:1"):
    return MediaRecord("media:1", digest or hashlib.sha256(b"data").hexdigest(),
                       length, display_name, state, location_key)


def test_explicit_private_bootstrap_and_reopen(tmp_path):
    path = tmp_path / "private" / "catalogue.sqlite3"
    catalogue = MediaCatalogue(path)
    with pytest.raises(Exception):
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
    with pytest.raises(ValueError, match="another digest"):
        catalogue.put(record(digest=hashlib.sha256(b"else").hexdigest()))


def test_digest_file_streams_and_returns_length(tmp_path):
    path = tmp_path / "payload"
    path.write_bytes(b"x" * (3 * 1024 * 1024 + 7))
    digest, length = MediaCatalogue.digest_file(path)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert length == path.stat().st_size
