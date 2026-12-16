"""Owned/mesh artwork must not be shadowed by a generated opening still."""
from types import SimpleNamespace

import pytest

import headless_portal_preview
import portal_catalogue_art
import portal_cover as pc
from portal_cover_cache import PreparedCoverCache
import queue_metadata

FRAME = pc.Art(b"\xff\xd8\xffframe\xff\xd9", "image/jpeg")
POSTER = pc.Art(b"\xff\xd8\xffposter\xff\xd9", "image/jpeg")
QUERY = ("episode", "curb your enthusiasm", 6, 10)
NAME = "Curb.Your.Enthusiasm.S06E10.1080p.WEBRip.x265-RARBG.mkv"


class Host(headless_portal_preview.HeadlessPreviewMixin):
    def __init__(self, path, cache):
        self.cfg = {"external_title_duration_lookup": True}
        self._prepared_covers = cache
        self._portal_queue_display_names = {str(path): NAME}
        self._closing = False
        self.jobs = []
        self.owner = SimpleNamespace(preview_media=lambda _: (
            "generation", SimpleNamespace(path=path, is_audio_only=False, has_video=False)))
        self._portal = SimpleNamespace(server=SimpleNamespace(
            cover_bridge=pc.CoverBridge(self.jobs.append, resolve=cache.resolve)))

    def _preview_submit(self, work, lane="media"):
        assert lane == "network"
        self.jobs.append(work)


def publish(host, path):
    doc = {"duration": 2123, "can_seek": True, "busy": False, "state": "PLAYING"}
    host._publish_preview(doc, str(path))
    return doc["cover_id"]


def test_mesh_staged_episode_prefers_catalogue_to_cached_frame(tmp_path, monkeypatch):
    path = tmp_path / "opaque-mesh-id.mkv"
    path.write_bytes(b"synthetic source")
    cache = PreparedCoverCache(tmp_path / "cache", generate=lambda _: FRAME)
    assert cache.resolve(pc.Cover(path, "opaque", None, False, True)) == FRAME
    host = Host(path, cache)
    seen = []

    def catalogue(query, provider, cancelled):
        seen.append(query)
        assert not cancelled()
        return POSTER

    monkeypatch.setattr(portal_catalogue_art, "resolve", catalogue)
    token = publish(host, path)
    assert len(host.jobs) == 1
    host.jobs.pop()()
    bridge = host._portal.server.cover_bridge
    assert bridge.request(token) == POSTER
    assert seen == [QUERY]
    assert publish(host, path) == token and not host.jobs
    host.cfg["external_title_duration_lookup"] = False
    other = publish(host, path)
    assert other != token and not bridge.current(token)
    host.jobs.pop()()
    assert bridge.request(other) == FRAME and seen == [QUERY]


@pytest.mark.parametrize("case", ["sidecar", "miss", "replaced", "cancelled"])
def test_local_artwork_fallback_and_fences(tmp_path, case):
    path = tmp_path / NAME
    path.write_bytes(b"original")
    cover = pc.Cover(path, NAME, None, False, True, QUERY)
    cache = PreparedCoverCache(tmp_path / "cache", generate=lambda _: FRAME)
    stopped = [False]
    if case == "sidecar":
        path.with_suffix(".jpg").write_bytes(POSTER.data)

    def catalogue(_cover, cancelled):
        assert case != "sidecar"
        if case == "replaced":
            path.write_bytes(b"replacement bytes")
        elif case == "cancelled":
            stopped[0] = True
        assert cancelled() == (case in {"replaced", "cancelled"})
        return None if case == "miss" else POSTER

    got = cache.resolve(cover, cancelled=lambda: stopped[0], catalogue_art=catalogue)
    assert got == {"sidecar": POSTER, "miss": FRAME, "replaced": None, "cancelled": None}[case]


def test_old_generated_video_namespace_is_not_reused(tmp_path):
    import hashlib
    path = tmp_path / NAME
    path.write_bytes(b"original")
    root = tmp_path / "cache"
    root.mkdir()
    old = hashlib.sha256(repr((1, queue_metadata.file_fingerprint(path), False)).encode("ascii")).hexdigest()
    (root / (old + ".art")).write_bytes(FRAME.data)
    cache = PreparedCoverCache(root, generate=lambda _: POSTER)
    cover = pc.Cover(path, NAME, None, False, True)
    assert cache.cached_generated(cover) is None
    assert cache.resolve(cover) == POSTER
