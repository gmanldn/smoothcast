"""Ring1: reviewed publisher hash manifest admission (#9186)."""
import hashlib
import json

import pytest

import publisher_manifest
import task_runtime
from magnet_catalogue import Catalogue
from torrent_metadata_cache import MetadataCache

LICENCE = "https://creativecommons.org/licenses/by/4.0/"


def _info(name=b"film.mp4", extra=b""):
    return (b"d6:lengthi5e4:name" + str(len(name)).encode() + b":" + name
            + b"12:piece lengthi16384e6:pieces20:" + b"x" * 20 + extra + b"e")


def _item(info, **changes):
    return {"infohash": {"type": "btih", "value": hashlib.sha1(info).hexdigest()},
            "title": "Open Film", "license": LICENCE, "kind": "film", **changes}


def _admit(tmp_path, items, infos, *, scope=None, enrolled=("webtorrent",), fetch=None):
    by_hash = {hashlib.sha1(i).hexdigest(): i for i in infos}
    cache = MetadataCache()
    catalogue = Catalogue(tmp_path / "cat" / "c.sqlite")
    data = json.dumps({"version": 1, "publisher": "webtorrent", "items": items}).encode()
    result = publisher_manifest.admit(
        data, enrolled=enrolled, fetch=fetch or (lambda key, _scope: by_hash.get(key)),
        cache=cache, catalogue=catalogue, scope=scope or task_runtime.Scope())
    return result, cache, catalogue


def test_verified_entry_is_admitted_with_publisher_and_size(tmp_path):
    info = _info()
    result, _, catalogue = _admit(tmp_path, [_item(info), _item(info)], [info])
    assert (result.admitted, result.rejected) == (1, {"duplicate": 1})
    rows = catalogue.lookup(hashlib.sha1(info).hexdigest())
    assert [(r["provider"], r["size"]) for r in rows] == [("webtorrent", 5)]


def test_multi_file_size_is_the_sum():
    info = (b"d5:filesld6:lengthi2eed6:lengthi3eee4:name1:d"
            b"12:piece lengthi1e6:pieces20:" + b"x" * 20 + b"e")
    assert publisher_manifest.payload_size(info) == 5


@pytest.mark.parametrize("info", [
    _info(extra=b"7:privatei1e"), _info(name=b""), b"not bencode", b"de", _info() + b"junk"])
def test_private_or_malformed_metainfo_is_never_cached_or_admitted(tmp_path, info):
    result, cache, catalogue = _admit(tmp_path, [_item(info)], [info])
    assert (result.admitted, result.rejected) == (0, {"unverified": 1})
    assert cache.get(hashlib.sha1(info).hexdigest()) is None
    assert catalogue.lookup(hashlib.sha1(info).hexdigest()) == []


def test_metainfo_for_another_hash_and_failing_fetch_are_refused(tmp_path):
    wanted = _item(_info())
    for fetch in (lambda k, s: _info(name=b"other"), lambda k, s: 1 / 0):
        result, _, _ = _admit(tmp_path, [wanted], [], fetch=fetch)
        assert result.rejected == {"unverified": 1}


def test_unauthorised_entries_are_refused_before_any_fetch(tmp_path):
    info = _info()
    fetched = []
    items = [_item(info, license="all rights reserved"),
             _item(info, infohash={"type": "btmh", "value": "a" * 40}), _item(info, title=""), 7]
    result, _, _ = _admit(tmp_path, items, [], fetch=lambda k, s: fetched.append(k))
    assert result.rejected == {"unlicensed": 1, "infohash": 1, "malformed": 2}
    assert fetched == []


def test_unenrolled_publisher_and_bad_manifest_raise(tmp_path):
    with pytest.raises(ValueError):
        _admit(tmp_path, [_item(_info())], [_info()], enrolled=())
    for data in (b"[", b"[]", b"x" * (publisher_manifest.MAX_MANIFEST_BYTES + 1),
                 b"[" * 100000):
        with pytest.raises(ValueError):
            publisher_manifest.admit(data, enrolled=("webtorrent",), fetch=None, cache=None,
                                     catalogue=None, scope=task_runtime.Scope())


def test_cancellation_writes_nothing(tmp_path):
    first, second = _info(), _info(name=b"two")
    scope = task_runtime.Scope()

    def fetch(key, _scope):
        if key == hashlib.sha1(second).hexdigest():
            scope.cancel()
            return second
        return first

    with pytest.raises(task_runtime.Cancelled):
        _admit(tmp_path, [_item(first), _item(second)], [], scope=scope, fetch=fetch)
    assert Catalogue(tmp_path / "cat" / "c.sqlite").lookup(hashlib.sha1(first).hexdigest()) == []
