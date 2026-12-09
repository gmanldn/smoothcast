"""External artwork uses only qualified public image sources, never arbitrary URLs."""
from types import SimpleNamespace

import pytest

import portal_cover as pc
import link_sandbox_probe
import link_acquisition

JPEG = b"\xff\xd8\xffimage\xff\xd9"
YT = "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"


@pytest.mark.parametrize("url,expected", [
    ("https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg?private=x", YT),
    ("https://image.tmdb.org/t/p/original/AbC123.jpg", "https://image.tmdb.org/t/p/w500/AbC123.jpg"),
    ("https://static.tvmaze.com/uploads/images/medium_portrait/1/42.jpg",
     "https://static.tvmaze.com/uploads/images/medium_portrait/1/42.jpg"),
    ("https://user:pass@i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg", None),
    ("https://i.ytimg.com.evil.example/vi/dQw4w9WgXcQ/hqdefault.jpg", None),
    ("http://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg", None),
    ("https://i.ytimg.com:443/vi/dQw4w9WgXcQ/hqdefault.jpg", None),
    ("https://192.168.1.20/cover.jpg", None),
    ("https://image.tmdb.org/t/p/w500/../secret.jpg", None),
    ("https://image.tmdb.org/t/p/w500/a%2fb.jpg", None),
    ("https://i.ytimg.com/arbitrary.jpg", None),
    (None, None),
])
def test_canonical_external_art(url, expected):
    assert pc.canonical_external_art(url) == expected


def test_exact_youtube_identity_has_thumbnail_without_receiver_image():
    assert pc.external_art_url({"display_name": "YouTube", "content_id": "dQw4w9WgXcQ"}) == YT
    assert pc.external_art_url({"display_name": "Netflix", "title": "A film"}) is None
    assert pc.external_art_url({"media_metadata": {"images": [
        {"url": "https://lan.local/a.jpg"},
        {"url": "https://image.tmdb.org/t/p/original/AbC123.jpg"},
    ]}}) == "https://image.tmdb.org/t/p/w500/AbC123.jpg"


def test_external_fetch_requires_qualified_worker_and_valid_image(monkeypatch):
    provider = SimpleNamespace(launcher="launcher", archive_curl="curl")
    cover = pc.ExternalCover(YT, "Video", None, "TV")
    qualified = [False]
    calls = []
    monkeypatch.setattr(link_sandbox_probe, "is_verified", lambda *a: qualified[0])
    def fetch(launcher, curl, url, limit, cancelled, deadline):
        calls.append((launcher, curl, url, limit))
        return JPEG
    monkeypatch.setattr(link_acquisition, "_archive_fetch", fetch)
    assert pc.fetch_external(cover, provider, lambda: False) is None
    assert not calls
    qualified[0] = True
    assert pc.fetch_external(cover, provider, lambda: False) == pc.Art(JPEG, "image/jpeg")
    assert calls == [("launcher", "curl", YT, pc.MAX_ART_BYTES)]
    assert pc.fetch_external(cover, provider, lambda: True) is None
    assert pc.fetch_external(cover._replace(url="https://example.com/secret"), provider,
                             lambda: False) is None
    monkeypatch.setattr(link_acquisition, "_archive_fetch", lambda *a: b"<html>")
    assert pc.fetch_external(cover, provider, lambda: False) is None


def test_external_cover_bridge_revokes_old_work_and_bounds_retry(monkeypatch):
    jobs, called = [], []
    now = [0.0]
    monkeypatch.setattr(pc.time, "monotonic", lambda: now[0])
    bridge = pc.CoverBridge(lambda work: pytest.fail("wrong lane"))
    cover = pc.ExternalCover(YT, "Video", None, "TV")
    def resolve(c, cancelled):
        assert not cancelled()
        called.append(c)
        return None
    def publish(c):
        return bridge.publish(c, start=jobs.append, resolve=resolve, retry_after=60)
    first = publish(cover)
    second = publish(cover._replace(title="New title"))
    assert first != second and not bridge.current(first)
    jobs.pop(0)()
    assert not called  # revoked work never fetches
    jobs.pop()()
    assert bridge.request(second) is False
    now[0] = 59
    assert publish(cover._replace(title="New title")) == second and not jobs
    now[0] = 60
    third = publish(cover._replace(title="New title"))
    assert third != second
    jobs.pop()()
    now[0] = 120
    fourth = publish(cover._replace(title="New title"))
    assert fourth != third
    jobs.pop()()
    now[0] = 1000
    assert publish(cover._replace(title="New title")) == fourth and not jobs
    assert len(called) == 3


def test_headless_external_art_uses_same_origin_token(monkeypatch):
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner

    host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
    jobs = []
    provider = object()
    bridge = pc.CoverBridge(lambda work: pytest.fail("external art used disk lane"))
    host._portal = SimpleNamespace(server=SimpleNamespace(
        cover_bridge=bridge, link_readiness_provider=provider))
    def submit(work, lane):
        assert lane == "network"
        jobs.append(work)
    monkeypatch.setattr(host, "_preview_submit", submit)
    monkeypatch.setattr(pc, "fetch_external", lambda c, p, cancelled: (
        pc.Art(JPEG, "image/jpeg") if p is provider and not cancelled() else None))
    doc = {"external": {"title": "Video", "receiver": "TV", "artwork": YT}}
    host._publish_preview(doc, None)
    token = doc["cover_id"]
    assert token and len(jobs) == 1
    jobs.pop()()
    assert bridge.request(token) == pc.Art(JPEG, "image/jpeg")
    host._publish_preview({"external": None}, None)
    assert not bridge.current(token)


def test_browser_external_view_retains_opaque_cover_token():
    import shutil
    import subprocess
    import portal
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    html = portal._HTML
    view = html[html.index("function liveView("):html.index("function renderNowIdentity(")]
    result = subprocess.run(["node", "-"], input=view + """
const assert=require("node:assert/strict");
const s=liveView({state:"EXTERNAL",cover_id:"opaque",external:{title:"Film",art:"https://image.tmdb.org/t/p/w500/foo.jpg",duration:90,position:5}});
assert.equal(s.cover_id,"opaque");
assert.equal(s.external_art,"");
assert.equal(s.can_preview,false);
""", text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
