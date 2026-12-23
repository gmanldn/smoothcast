"""Prepared cover cache and Live reuse, synthetic bytes only."""
from __future__ import annotations

import portal_cover as pc
from portal_cover_cache import PreparedCoverCache

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
JPEG = b"\xff\xd8\xff" + b"fixture" + b"\xff\xd9"


def _cover(path, audio=False, embedded=True):
    return pc.Cover(path, path.stem, None, audio, embedded)


def test_prepared_cover_reused_after_restart_and_replacement_invalidates(tmp_path):
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"first")
    calls = []

    def generate(cover):
        calls.append(cover.path)
        return pc.Art(JPEG, "image/jpeg")

    root = tmp_path / "cache"
    first = PreparedCoverCache(root, generate=generate)
    assert first.resolve(_cover(media)) == pc.Art(JPEG, "image/jpeg")
    second = PreparedCoverCache(root, generate=generate)
    assert second.resolve(_cover(media)) == pc.Art(JPEG, "image/jpeg")
    assert calls == [media]
    media.write_bytes(b"replacement with different size")
    assert second.resolve(_cover(media)) == pc.Art(JPEG, "image/jpeg")
    assert calls == [media, media]


def test_sidecar_always_wins_and_audio_setting_is_respected(tmp_path):
    media = tmp_path / "track.mp3"
    media.write_bytes(b"audio")
    calls = []
    cache = PreparedCoverCache(tmp_path / "cache",
                               generate=lambda cover: calls.append(cover) or pc.Art(JPEG, "image/jpeg"))
    assert cache.resolve(_cover(media, audio=True, embedded=False)) is None
    assert not calls
    assert cache.resolve(_cover(media, audio=True)) == pc.Art(JPEG, "image/jpeg")
    assert cache.resolve(_cover(media, audio=True, embedded=False)) is None
    (tmp_path / "poster.png").write_bytes(PNG)
    assert cache.resolve(_cover(media, audio=True, embedded=False)) == pc.Art(PNG, "image/png")
    assert len(calls) == 1


def test_cancelled_or_replaced_during_generation_never_publishes(tmp_path):
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"first")
    root = tmp_path / "cache"

    def replace(_cover):
        media.write_bytes(b"new generation")
        return pc.Art(JPEG, "image/jpeg")

    cache = PreparedCoverCache(root, generate=replace)
    assert cache.resolve(_cover(media)) is None
    assert not list(root.glob("*.art"))
    cancelled = [False]

    def cancel(_cover):
        cancelled[0] = True
        return pc.Art(JPEG, "image/jpeg")

    cache = PreparedCoverCache(root, generate=cancel)
    assert cache.resolve(_cover(media), cancelled=lambda: cancelled[0]) is None
    assert not list(root.glob("*.art"))


def test_private_cache_is_bounded_and_corrupt_result_is_rebuilt(tmp_path):
    root = tmp_path / "cache"
    calls = []
    cache = PreparedCoverCache(root, max_entries=1, max_bytes=len(JPEG),
                               generate=lambda cover: calls.append(cover) or pc.Art(JPEG, "image/jpeg"))
    media = tmp_path / "one.mp4"
    media.write_bytes(b"one")
    assert cache.resolve(_cover(media)) == pc.Art(JPEG, "image/jpeg")
    next(root.glob("*.art")).write_bytes(b"corrupt")
    assert cache.resolve(_cover(media)) == pc.Art(JPEG, "image/jpeg")
    assert len(calls) == 2
    other = tmp_path / "two.mp4"
    other.write_bytes(b"two")
    assert cache.resolve(_cover(other)) == pc.Art(JPEG, "image/jpeg")
    entries = list(root.glob("*.art"))
    assert len(entries) == 1 and sum(x.stat().st_size for x in entries) <= len(JPEG)
