"""Guards for the prepared cover cache (#4414): key, sidecar, cancellation, peer, symlink and bound rules."""
from __future__ import annotations

import os

import pytest

import portal_cover as pc
import queue_metadata
from portal_cover_cache import MAX_BYTES, MAX_ENTRIES, PreparedCoverCache

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
JPEG = b"\xff\xd8\xff" + b"fixture" + b"\xff\xd9"
ART = pc.Art(JPEG, "image/jpeg")


def _cover(path, audio=False, embedded=True):
    return pc.Cover(path, path.stem, None, audio, embedded)


def _media(tmp_path, name="movie.mp4", data=b"first"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _arts(root):
    return sorted(root.glob("*.art"))


def test_audio_and_video_modes_do_not_share_an_entry(tmp_path):
    media = _media(tmp_path)
    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: pc.Art(PNG, "image/png") if c.audio else ART)
    assert cache.resolve(_cover(media)) == ART
    assert cache.resolve(_cover(media, audio=True)) == pc.Art(PNG, "image/png")


def test_cached_generated_hides_audio_art_when_embedded_art_is_off(tmp_path):
    media = _media(tmp_path, "t.mp3")
    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    assert cache.resolve(_cover(media, audio=True)) == ART
    assert cache.cached_generated(_cover(media, audio=True)) == ART
    assert cache.cached_generated(_cover(media, audio=True, embedded=False)) is None


def test_cached_generated_refuses_a_replaced_file(tmp_path, monkeypatch):
    media = _media(tmp_path)
    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    cache.resolve(_cover(media))
    real = pc._read

    def read_then_replace(target):
        hit = real(target)
        media.write_bytes(b"replaced while reading")
        return hit

    monkeypatch.setattr(pc, "_read", read_then_replace)
    assert cache.cached_generated(_cover(media)) is None


def test_cancelled_before_start_returns_nothing_even_with_a_sidecar(tmp_path):
    media = _media(tmp_path)
    (tmp_path / "poster.png").write_bytes(PNG)
    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    assert cache.resolve(_cover(media), cancelled=lambda: True) is None


def test_cancel_during_sidecar_or_cache_read_publishes_nothing(tmp_path, monkeypatch):
    media = _media(tmp_path)
    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    cache.resolve(_cover(media))
    state = {"cancel": False}
    real_read = pc._read

    def read_and_cancel(target):
        hit = real_read(target)
        state["cancel"] = state["cancel"] or target.suffix == ".art"
        return hit

    monkeypatch.setattr(pc, "_read", read_and_cancel)
    assert cache.resolve(_cover(media), cancelled=lambda: state["cancel"]) is None
    monkeypatch.undo()
    state["cancel"] = False
    (tmp_path / "poster.png").write_bytes(PNG)
    real_find = pc.find_sidecar

    def find_and_cancel(cover):
        found = real_find(cover)
        state["cancel"] = True
        return found

    monkeypatch.setattr(pc, "find_sidecar", find_and_cancel)
    assert cache.resolve(_cover(media), cancelled=lambda: state["cancel"]) is None


def test_peer_art_is_returned_but_never_persisted(tmp_path):
    media = _media(tmp_path)
    calls = []
    root = tmp_path / "c"
    cache = PreparedCoverCache(root, generate=lambda c: calls.append(c) or ART)
    remote = pc.Art(PNG, "image/png")
    assert cache.resolve(_cover(media), peer_art=lambda c: remote) == remote
    assert not calls and not _arts(root)


def test_peer_failure_falls_back_to_local_generation(tmp_path):
    media = _media(tmp_path)

    def broken(_cover_):
        raise RuntimeError("peer down")

    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    assert cache.resolve(_cover(media), peer_art=broken) == ART


def test_cancel_during_peer_lookup_returns_nothing(tmp_path):
    media = _media(tmp_path)
    state = {"cancel": False}

    def peer(_c):
        state["cancel"] = True
        return pc.Art(PNG, "image/png")

    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    assert cache.resolve(_cover(media), cancelled=lambda: state["cancel"], peer_art=peer) is None


def test_missing_generated_art_is_not_cached(tmp_path):
    media = _media(tmp_path)
    root = tmp_path / "c"
    cache = PreparedCoverCache(root, generate=lambda c: None)
    assert cache.resolve(_cover(media)) is None
    assert not _arts(root)


@pytest.mark.parametrize("art", [pc.Art(JPEG, "image/png"), pc.Art(bytearray(JPEG), "image/jpeg"),
                                 pc.Art(b"", "image/jpeg")], ids=["mime-mismatch", "not-bytes", "empty"])
def test_invalid_generated_art_is_refused(tmp_path, art):
    media = _media(tmp_path)
    root = tmp_path / "c"
    cache = PreparedCoverCache(root, generate=lambda c: art)
    assert cache.resolve(_cover(media)) is None
    assert not _arts(root)


def test_oversize_generated_art_is_refused(tmp_path, monkeypatch):
    media = _media(tmp_path)
    root = tmp_path / "c"
    monkeypatch.setattr(pc, "MAX_ART_BYTES", len(JPEG) - 1)
    cache = PreparedCoverCache(root, generate=lambda c: ART)
    assert cache.resolve(_cover(media)) is None
    assert not _arts(root)


def test_replacement_after_save_is_not_published(tmp_path):
    media = _media(tmp_path)
    cache = PreparedCoverCache(tmp_path / "c", generate=lambda c: ART)
    save = cache._save

    def save_then_replace(target, data):
        save(target, data)
        media.write_bytes(b"replaced right after the write")

    cache._save = save_then_replace
    assert cache.resolve(_cover(media)) is None


def test_entry_larger_than_the_byte_cap_is_returned_but_not_stored(tmp_path):
    media = _media(tmp_path)
    root = tmp_path / "c"
    cache = PreparedCoverCache(root, max_bytes=len(JPEG) - 1, generate=lambda c: ART)
    assert cache.resolve(_cover(media)) == ART
    assert not _arts(root)


def test_unwritable_cache_never_interrupts_the_caller(tmp_path):
    media = _media(tmp_path)
    blocker = tmp_path / "c"
    blocker.write_bytes(b"a file where the directory should be")
    cache = PreparedCoverCache(blocker, generate=lambda c: ART)
    assert cache.resolve(_cover(media)) == ART


def test_symlinked_cache_root_is_neither_read_nor_written(tmp_path):
    media = _media(tmp_path)
    real = tmp_path / "real"
    cache = PreparedCoverCache(real, generate=lambda c: ART)
    assert cache.resolve(_cover(media)) == ART
    assert cache.cached_generated(_cover(media)) == ART
    link = tmp_path / "link"
    link.symlink_to(real)
    calls = []
    linked = PreparedCoverCache(link, generate=lambda c: calls.append(c) or pc.Art(PNG, "image/png"))
    assert linked.cached_generated(_cover(media)) is None
    assert linked.resolve(_cover(media)) == pc.Art(PNG, "image/png") and calls
    other = _media(tmp_path, "other.mp4", b"other")
    assert linked.resolve(_cover(other)) == pc.Art(PNG, "image/png")
    assert len(_arts(real)) == 1


def test_eviction_drops_the_oldest_entry_first(tmp_path):
    root = tmp_path / "c"
    cache = PreparedCoverCache(root, max_entries=1, generate=lambda c: ART)
    first, second = _media(tmp_path, "a.mp4", b"a"), _media(tmp_path, "b.mp4", b"b")
    cache.resolve(_cover(first))
    old = next(root.glob("*.art"))
    os.utime(old, ns=(1, 1))
    cache.resolve(_cover(second))
    kept = _arts(root)
    assert kept == [cache._target(queue_metadata.file_fingerprint(second), False)]


@pytest.mark.parametrize("limits", [{"max_entries": 1}, {"max_bytes": len(JPEG)}], ids=["count", "bytes"])
def test_each_cap_evicts_on_its_own(tmp_path, limits):
    root = tmp_path / "c"
    cache = PreparedCoverCache(root, generate=lambda c: ART, **limits)
    for name in ("a", "b", "c"):
        cache.resolve(_cover(_media(tmp_path, name + ".mp4", name.encode())))
    assert len(_arts(root)) == 1


def test_eviction_ignores_symlinked_entries(tmp_path):
    root = tmp_path / "c"
    outside = tmp_path / "outside.art"
    outside.write_bytes(b"x")
    os.utime(outside, ns=(1, 1))
    cache = PreparedCoverCache(root, max_entries=1, generate=lambda c: ART)
    cache.resolve(_cover(_media(tmp_path, "a.mp4", b"a")))
    (root / "link.art").symlink_to(outside)
    cache.resolve(_cover(_media(tmp_path, "b.mp4", b"b")))
    assert (root / "link.art").is_symlink() and outside.exists()


def test_limits_are_clamped_to_the_module_maximums(tmp_path):
    cache = PreparedCoverCache(tmp_path / "c", max_bytes=10 ** 12, max_entries=10 ** 6)
    assert cache.max_bytes == MAX_BYTES and cache.max_entries == MAX_ENTRIES
