"""Remote copy framing and cleanup regressions; no real receivers or network."""
import pytest

import fingerprint
import house_fetch as hf


class Reply:
    def __init__(self, status, headers, chunks=()):
        self.status = status
        self.headers = headers
        self.chunks = iter(chunks)

    def getheader(self, name):
        return self.headers.get(name)

    def read(self, size):
        return next(self.chunks, b"")


class Connection:
    def __init__(self, reply):
        self.reply = reply
        self.closed = False

    def request(self, *args, **kwargs):
        pass

    def getresponse(self):
        return self.reply

    def close(self):
        self.closed = True


@pytest.mark.parametrize("headers", [
    {"Content-Length": "3", "Content-Range": "bytes 0-2/6"},
    {"Content-Length": "3", "Content-Range": "bytes 3-5/7"},
    {"Content-Length": "2", "Content-Range": "bytes 3-5/6"},
    {"Content-Length": "3"},
])
def test_invalid_resume_never_appends_and_closes_connection(tmp_path, headers):
    key = "qh:" + "a" * 32
    final = hf.cache_path(tmp_path, key, ".mkv")
    part = final.with_name(final.name + ".part")
    part.write_bytes(b"abc")
    conn = Connection(Reply(206, headers, [b"def"]))
    with pytest.raises(hf.FetchError, match="resume range"):
        hf.fetch("http://127.0.0.1:80/", key, tmp_path, suffix=".mkv",
                 connect=lambda *a, **kw: conn, min_free=0)
    assert conn.closed
    assert part.read_bytes() == b"abc"
    assert not final.exists()


def test_rejected_origin_closes_connection(tmp_path):
    conn = Connection(Reply(404, {}))
    with pytest.raises(hf.FetchError):
        hf.fetch("http://127.0.0.1:80/", "qh:" + "a" * 32, tmp_path,
                 connect=lambda *a, **kw: conn, min_free=0)
    assert conn.closed


def test_cancelled_cache_hit_is_not_delivered(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"abc")
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    source.rename(final)
    with pytest.raises(hf.FetchError, match="Cancelled"):
        hf.fetch("http://127.0.0.1:80/", key, tmp_path, cancelled=lambda: True)
    assert final.read_bytes() == b"abc"


def test_valid_resume_returns_verified_file_and_closes_connection(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"abcdef")
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    final.with_name(final.name + ".part").write_bytes(b"abc")
    conn = Connection(Reply(206, {"Content-Length": "3",
                                  "Content-Range": "bytes 3-5/6"}, [b"def"]))
    path = hf.fetch("http://127.0.0.1:80/", key, tmp_path,
                    connect=lambda *a, **kw: conn, min_free=0)
    assert path == final and path.read_bytes() == b"abcdef"
    assert conn.closed


def test_cancel_at_last_byte_recovers_complete_partial_without_retransmission(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"complete fixture")
    data = source.read_bytes()
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    part = final.with_name(final.name + ".part")
    conn = Connection(Reply(200, {"Content-Length": str(len(data))}, [data]))
    stopped = []

    def progress(have, total):
        if have == total:
            stopped.append(True)

    with pytest.raises(hf.FetchError, match="Cancelled"):
        hf.fetch("http://127.0.0.1:80/", key, tmp_path, min_free=0,
                 connect=lambda *a, **kw: conn, progress=progress,
                 cancelled=lambda: bool(stopped))
    assert conn.closed and part.read_bytes() == data and not final.exists()

    def offline(*args, **kwargs):
        pytest.fail("complete partial recovery must not contact a peer")

    assert hf.fetch("http://127.0.0.1:80/", key, tmp_path, min_free=0,
                    connect=offline) == final
    assert final.read_bytes() == data and not part.exists()


def test_verified_cache_survives_lru_touch_failure(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"verified offline media")
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    source.rename(final)

    def denied(*args, **kwargs):
        raise PermissionError("timestamp update denied")

    def offline(*args, **kwargs):
        pytest.fail("verified local media must not require a peer")

    monkeypatch.setattr(hf.os, "utime", denied)
    assert hf.fetch("http://127.0.0.1:80/", key, tmp_path, connect=offline) == final
    assert final.read_bytes() == b"verified offline media"


def test_cache_disappearance_during_lru_touch_is_a_miss(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"verified media")
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    source.rename(final)

    def vanished(path):
        path.unlink()
        raise FileNotFoundError("evicted concurrently")

    monkeypatch.setattr(hf.os, "utime", vanished)
    assert hf.cached(tmp_path, key, ".bin") is None
    assert not final.exists()


def test_corrupt_cache_is_not_rescued_by_lru_touch_failure(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"verified")
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    final.write_bytes(b"corrupt!")

    def unexpected(*args, **kwargs):
        pytest.fail("unverified media must not be touched")

    monkeypatch.setattr(hf.os, "utime", unexpected)
    assert hf.cached(tmp_path, key, ".bin") is None
    assert not final.exists()


def test_marked_partial_cannot_resume_without_whole_file_verification(tmp_path):
    import hashlib

    data = b"abcdef"
    source = tmp_path / "source"
    source.write_bytes(data)
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    part = final.with_name(final.name + ".part")
    part.write_bytes(data[:3])
    marker = hf.house_verify.marker(part)
    marker.touch()
    headers = {"Content-Length": "3", "Content-Range": "bytes 3-5/6"}
    legacy = Connection(Reply(206, headers, [data[3:]]))

    with pytest.raises(hf.Interrupted, match="cannot confirm"):
        hf.fetch("http://127.0.0.1:80/", key, tmp_path, min_free=0,
                 connect=lambda *a, **kw: legacy)
    assert legacy.closed
    assert marker.exists() and part.read_bytes() == data[:3]
    assert not final.exists()

    modern = Connection(Reply(206, {**headers, "X-SmoothCast-Digest": "sha256"}, [data[3:]]))
    proof = Connection(Reply(200, {"X-SmoothCast-SHA256": hashlib.sha256(data).hexdigest()}))
    connections = iter([modern, proof])
    assert hf.fetch("http://127.0.0.1:80/", key, tmp_path, min_free=0,
                    connect=lambda *a, **kw: next(connections)) == final
    assert modern.closed and proof.closed
    assert final.read_bytes() == data and not part.exists() and not marker.exists()


def test_clean_legacy_restart_does_not_inherit_discarded_partial_marker(tmp_path):
    data = b"abcdef"
    source = tmp_path / "source"
    source.write_bytes(data)
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    part = final.with_name(final.name + ".part")
    part.write_bytes(b"abc")
    marker = hf.house_verify.marker(part)
    marker.touch()
    legacy = Connection(Reply(200, {"Content-Length": str(len(data))}, [data]))
    assert hf.fetch("http://127.0.0.1:80/", key, tmp_path, min_free=0,
                    connect=lambda *a, **kw: legacy) == final
    assert legacy.closed and final.read_bytes() == data
    assert not marker.exists() and not part.exists()


def test_fresh_legacy_partial_can_resume_without_digest(tmp_path):
    part = tmp_path / "media.part"
    part.write_bytes(b"abc")
    hf.house_verify.note(part, Reply(206, {}))
    assert not hf.house_verify.marker(part).exists()
    assert part.read_bytes() == b"abc"


def _film(tmp_path):
    """A film, its key, and the same film damaged where the sampled key does not look."""
    data = bytes(range(256)) * (5 * fingerprint.CHUNK // 256)
    at = fingerprint.CHUNK * 3 // 2
    damaged = data[:at] + b"\xff\x00" * 8 + data[at + 16:]
    source = tmp_path / "source"
    source.write_bytes(damaged)
    key = fingerprint.quick_hash(source)
    source.write_bytes(data)
    assert damaged != data and fingerprint.quick_hash(source) == key
    return data, damaged, key


def _proof(data):
    import hashlib
    return Connection(Reply(200, {"X-SmoothCast-SHA256": hashlib.sha256(data).hexdigest()}))


@pytest.mark.parametrize("case", ["exact", "damaged", "offline"])
def test_a_complete_partial_is_published_only_once_every_byte_is_confirmed(tmp_path, case):
    """Recovery without sending the film again still checks the whole of it (#7944, #10109)."""
    data, damaged, key = _film(tmp_path)
    final = hf.cache_path(tmp_path, key, ".mkv")
    part = final.with_name(final.name + ".part")
    part.write_bytes(damaged if case == "damaged" else data)
    marker = hf.house_verify.marker(part)
    marker.touch()
    asked = []

    def connect(*args, **kwargs):
        if case == "offline":
            raise OSError("fixture peer offline")
        conn = _proof(data)
        conn.request = lambda method, *a, **kw: asked.append(method)
        return conn

    def fetch():
        return hf.fetch("http://127.0.0.1:80/", key, tmp_path, suffix=".mkv", min_free=0, connect=connect)

    if case == "exact":
        assert fetch() == final and final.read_bytes() == data
        assert not part.exists() and not marker.exists()
    elif case == "damaged":
        with pytest.raises(hf.FetchError, match="damaged"):
            fetch()
        assert not final.exists() and not part.exists() and not marker.exists()
    else:
        with pytest.raises(hf.Interrupted):
            fetch()
        assert not final.exists() and part.read_bytes() == data and marker.exists()
    assert asked == ([] if case == "offline" else ["HEAD"])     # the film itself is never sent again


def test_forgetting_an_upload_during_a_copy_does_not_skip_the_whole_file_check(tmp_path):
    """Deleting the same film's old upload must not let a damaged copy through (#10109)."""
    from types import SimpleNamespace

    import mesh_cache_forget

    data, damaged, key = _film(tmp_path)
    cache = tmp_path / "house"
    final = hf.cache_path(cache, key, ".mkv")
    part = final.with_name(final.name + ".part")
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=cache))
    film = Connection(Reply(200, {"Content-Length": str(len(data)), "X-SmoothCast-Digest": "sha256"},
                            [damaged[at:at + hf.CHUNK] for at in range(0, len(damaged), hf.CHUNK)]))
    connections = iter([film, _proof(data)])
    forgotten = []

    def progress(have, total):
        if not forgotten:
            forgotten.append(mesh_cache_forget.forget(server, key))

    with pytest.raises(hf.FetchError, match="damaged"):
        hf.fetch("http://127.0.0.1:80/", key, cache, suffix=".mkv", min_free=0, progress=progress,
                 connect=lambda *a, **kw: next(connections))
    assert forgotten == [0]
    assert not final.exists() and not part.exists()
