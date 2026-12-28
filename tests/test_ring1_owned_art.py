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


@pytest.mark.parametrize("case", ["unique", "remakes", "tv_collision"])
def test_owned_bare_title_uses_real_catalogue_qualification(tmp_path, monkeypatch, case):
    """A safe display alias may be searched but cannot itself identify a work."""
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    path = tmp_path / "opaque-mesh-id.mkv"
    path.write_bytes(b"synthetic source")
    cache = PreparedCoverCache(tmp_path / "local", generate=lambda _: FRAME)
    assert cache.resolve(pc.Cover(path, "opaque", None, False, True)) == FRAME
    host = Host(path, cache)
    host._portal_queue_display_names[str(path)] = "The King and I"
    query = ("programme", "the king and i", 0, 0)
    url = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
    movie = {"kind": "feature-movie", "trackName": "The King and I",
             "releaseDate": "1956-06-28", "artworkUrl100": url}
    calls = []
    images = []

    def fetch(endpoint):
        calls.append(endpoint)
        if "tvmaze.com" in endpoint:
            return [{"show": {"name": "The King and I"}}] if case == "tv_collision" else []
        assert "itunes.apple.com" in endpoint
        rows = [movie, {**movie, "releaseDate": "1999-03-19"}] if case == "remakes" else [movie]
        return {"results": rows}

    def fetch_image(endpoint):
        images.append(endpoint)
        return POSTER.data

    original_resolve = portal_catalogue_art.resolve

    def resolve(identity, provider, cancelled):
        assert identity == query
        return original_resolve(identity, provider, cancelled,
                                cache=PreparedCoverCache(tmp_path / "catalogue"),
                                fetch=fetch, fetch_image=fetch_image)

    monkeypatch.setattr(portal_catalogue_art, "resolve", resolve)
    token = publish(host, path)
    assert len(host.jobs) == 1
    host.jobs.pop()()
    bridge = host._portal.server.cover_bridge
    assert bridge.request(token) == (POSTER if case == "unique" else FRAME)
    assert len(calls) == (1 if case == "tv_collision" else 2)
    assert images == ([url.replace("100x100bb", "600x600bb")] if case == "unique" else [])
    assert all("opaque-mesh-id" not in endpoint for endpoint in calls)
    assert publish(host, path) == token and not host.jobs

    host.cfg["external_title_duration_lookup"] = False
    other = publish(host, path)
    assert other != token and not bridge.current(token)
    host.jobs.pop()()
    assert bridge.request(other) == FRAME
    assert len(calls) == (1 if case == "tv_collision" else 2)


@pytest.mark.parametrize("name", ["/private/The King and I.mkv", "https://example.org/movie",
                                  "The King and I extended cut"])
def test_owned_bare_title_rejects_unsafe_or_unqualified_alias(tmp_path, name):
    path = tmp_path / "opaque.mkv"
    host = Host(path, PreparedCoverCache(tmp_path / "cache"))
    assert host._owned_cover(path, name, False, True).query is None


@pytest.mark.parametrize("sidecar", [False, True])
def test_owned_live_rich_metadata_keeps_measured_clock_and_reuses_durable_cache(tmp_path, monkeypatch, sidecar):
    from external_metadata_cache import MetadataCache

    path = tmp_path / "opaque-mesh-id.mkv"
    path.write_bytes(b"synthetic source")
    if sidecar:
        path.with_suffix(".jpg").write_bytes(POSTER.data)
    name = "The King and I"
    query = ("programme", "the king and i", 0, 0)
    calls = []
    record = {"kind": "film", "title": name, "year": 1956, "runtime": 8000,
              "provider": "Apple", "provider_id": 12345, "confidence": 0.95,
              "match_basis": "exact_title_unique_provider_id", "imdb_id": "tt0049408",
              "description": "Synthetic synopsis", "genres": ["Musical"]}

    def lookup(identity, cancelled):
        assert identity == query and not cancelled()
        calls.append(identity)
        return record

    monkeypatch.setattr(portal_catalogue_art, "resolve", lambda *args: None)
    db = tmp_path / "metadata.sqlite3"

    def make_host():
        host = Host(path, PreparedCoverCache(tmp_path / "local", generate=lambda _: FRAME))
        host.owner.external = SimpleNamespace(duration_cache=SimpleNamespace(path=db))
        host._portal_queue_display_names[str(path)] = name
        host._portal.server.link_readiness_provider = SimpleNamespace(title_metadata=lookup)
        return host

    def status(host, item=path):
        doc = {"duration": 7998, "position": 50, "can_seek": True, "busy": False, "state": "PLAYING"}
        host._publish_preview(doc, str(item) if item else None)
        assert (doc["duration"], doc["position"], doc["can_seek"]) == (7998, 50, True)
        return doc

    host = make_host()
    assert status(host).get("rich_metadata") is None
    assert len(host.jobs) == 2
    while host.jobs:
        host.jobs.pop(0)()
    rich = status(host)
    assert host._portal.server.cover_bridge.request(rich["cover_id"]) == (POSTER if sidecar else FRAME)
    assert rich["cover_year"] == 1956
    assert rich["rich_metadata"]["genres"] == ["Musical"]
    assert "Synthetic synopsis" in rich["media_details"]
    assert {"label": "IMDb", "href": "https://www.imdb.com/title/tt0049408/"} in rich["industry_links"]
    assert "artwork" not in rich["rich_metadata"]
    assert calls == [query]

    # The actual room change detector must wake for either metadata field
    # independently, but not for a mere advancing playback clock.
    import portal

    fields = ("rich_metadata", "industry_links")
    state = [{key: value for key, value in rich.items() if key not in fields}]
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=lambda: (1, state[0]), uploads=None, link_jobs=None,
        room=SimpleNamespace(seq=1)))
    def event_key():
        return portal._Handler._event_key(handler)
    original = event_key()
    for field in fields:
        state[0][field] = rich[field]
        assert event_key() != original, field
        del state[0][field]
        assert event_key() == original
    state[0].update({field: rich[field] for field in fields})
    enriched = event_key()
    state[0]["position"] += 1
    assert event_key() == enriched
    assert enriched != original
    assert MetadataCache(db).get(query)["description"] == "Synthetic synopsis"

    restarted = make_host()
    status(restarted)
    while restarted.jobs:
        restarted.jobs.pop(0)()
    assert status(restarted)["cover_year"] == 1956
    assert calls == [query]
    restarted.cfg["external_title_duration_lookup"] = False
    assert status(restarted).get("rich_metadata") is None
    assert status(restarted, None).get("rich_metadata") is None


def test_owned_live_metadata_drops_superseded_work(tmp_path, monkeypatch):
    path = tmp_path / "opaque.mkv"
    path.write_bytes(b"synthetic source")
    host = Host(path, PreparedCoverCache(tmp_path / "local", generate=lambda _: FRAME))
    host.owner.external = SimpleNamespace(duration_cache=SimpleNamespace(path=tmp_path / "metadata.sqlite3"))
    host._portal_queue_display_names[str(path)] = "The King and I"
    monkeypatch.setattr(portal_catalogue_art, "resolve", lambda *args: None)
    calls = []

    def lookup(query, cancelled):
        calls.append(query)
        return None

    host._portal.server.link_readiness_provider = SimpleNamespace(title_metadata=lookup)
    publish(host, path)
    assert len(host.jobs) == 2
    doc = {"duration": 0, "can_seek": False, "busy": False, "state": "IDLE"}
    host._publish_preview(doc, None)
    while host.jobs:
        host.jobs.pop(0)()
    assert calls == []
    assert doc.get("rich_metadata") is None
