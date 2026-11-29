"""Headless regressions for the identity of pre-probed queue files."""
import os

import queue_metadata as qm


def test_atomic_replacement_with_preserved_size_and_mtime(tmp_path):
    path = tmp_path / "film.mkv"
    path.write_bytes(b"old")
    before = path.stat()
    old = object()
    fresh = object()
    fingerprint = qm.file_fingerprint(path)
    cache = {str(path): (fingerprint, old)}
    assert qm.cached_media(cache, path) is old
    assert qm.media_for_cast(cache[str(path)], path, lambda _: fresh) == (old, fingerprint)

    replacement = tmp_path / "new.mkv"
    replacement.write_bytes(b"new")
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, path)
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert qm.cached_media(cache, path) is None
    assert qm.media_for_cast(cache[str(path)], path, lambda _: fresh) == (fresh, None)
    published = {}
    qm.publish_media(published, [str(path)], {str(path): qm.MediaProbe(fingerprint, old)})
    assert not published


def test_missing_identity_is_never_a_cache_hit(tmp_path):
    path = tmp_path / "missing.mkv"
    old = object()
    fresh = object()
    cache = {str(path): (None, old)}
    assert qm.cached_media(cache, path) is None
    assert qm.media_for_cast(cache[str(path)], path, lambda _: fresh) == (fresh, None)
    published = {}
    qm.publish_media(published, [str(path)], {str(path): qm.MediaProbe(None, old)})
    assert not published


def test_display_validation_is_single_flight_and_fenced(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import queue_metadata as qm

    path = tmp_path / "film.mp4"
    path.write_bytes(b"original")
    cache = {str(path): (qm.file_fingerprint(path), SimpleNamespace(title="Original"))}
    now, jobs, checks = [10.0], [], []
    real = qm.file_fingerprint

    def fingerprint(value):
        checks.append(value)
        return real(value)

    def submit(work, **kwargs):
        jobs.append((work, kwargs))
        return True

    monkeypatch.setattr(qm, "file_fingerprint", fingerprint)
    reader = qm.DisplayMediaReader(submit, clock=lambda: now[0])
    for _ in range(100):
        assert reader.get(cache, [str(path)]) == {}
    assert not checks and len(jobs) == 1
    work, cb = jobs.pop()
    cb["done"](work())
    assert len(checks) == 1
    assert reader.get(cache, [str(path)])[str(path)].title == "Original"
    assert len(checks) == 1
    now[0] += 1
    reader.get(cache, [str(path)])
    work, cb = jobs.pop()
    replacement = tmp_path / "new.mp4"
    replacement.write_bytes(b"replacement")
    replacement.replace(path)
    cb["done"](work())
    assert reader.get(cache, [str(path)]) == {}
    assert qm.cached_media(cache, path) is None


def test_display_validation_never_shows_replaced_cache_entry_or_expired_result(tmp_path):
    from types import SimpleNamespace
    import queue_metadata as qm

    path = tmp_path / "film.mp4"
    path.write_bytes(b"media")
    key = str(path)
    cache = {key: (qm.file_fingerprint(path), SimpleNamespace(title="Old"))}
    now, jobs = [10.0], []

    def submit(work, **kwargs):
        jobs.append((work, kwargs))
        return True

    reader = qm.DisplayMediaReader(submit, clock=lambda: now[0])
    reader.get(cache, [key])
    work, cb = jobs.pop()
    result = work()
    cache[key] = (qm.file_fingerprint(path), SimpleNamespace(title="New"))
    cb["done"](result)
    assert reader.get(cache, [key]) == {}
    now[0] += 1.0
    reader.get(cache, [key])
    work, cb = jobs.pop()
    result = work()
    now[0] += 4
    cb["done"](result)
    assert reader.get(cache, [key]) == {}
