import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import pwa_manifest as pw


def test_manifest_is_standalone_and_start_url_carries_no_secrets():
    m = json.loads(pw.manifest(start_url="/?token=SECRET"))
    assert m["display"] == "standalone" and m["start_url"] == "/" and "SECRET" not in json.dumps(m)
    assert json.loads(pw.manifest(start_url="//evil.com"))["start_url"] == "/"
    assert json.loads(pw.manifest(start_url="/room"))["start_url"] == "/room"


def test_only_exact_shell_assets_are_cacheable():
    assert all(pw.cacheable(p) for p in pw.SHELL_ASSETS)
    for p in ("/api/status", "/pair", "/queue", "/media/a.mp4", "/history", "/static/app.js?x=1", "/events", "/other"):
        assert not pw.cacheable(p), p
    assert not pw.cacheable("/static/app.js", "POST")


def test_install_offer_requires_secure_https_lan_and_explains_otherwise():
    assert pw.install_offer(True, True, True)["offer"]
    http = pw.install_offer(False, True, False)
    assert not http["offer"] and "HTTPS" in http["message"]
    assert not pw.install_offer(True, False, True)["offer"]


def test_service_worker_excludes_api_and_uses_allowlist_only():
    js = pw.service_worker()
    assert "/offline.html" in js and "/api/" not in js and "u.search" in js and "caches.delete" in js


def test_manifest_has_stable_id_description_and_maskable_icons_for_every_size():
    m = json.loads(pw.manifest())
    assert m["id"] == "/" and m["description"] and m["lang"] == "en"
    for size in ("192x192", "512x512"):
        purposes = {i["purpose"] for i in m["icons"] if i["sizes"] == size}
        assert purposes == {"any", "maskable"}, size
    assert {i["src"] for i in m["icons"]} <= set(pw.SHELL_ASSETS), "icons must be cacheable shell assets"


def test_worker_cache_name_follows_the_shell_bytes():
    """#3457: a changed offline page or icon must change sw.js, or installed apps keep the old copy."""
    old, new = pw.shell_digest([b"page v1", b"icon"]), pw.shell_digest([b"page v2", b"icon"])
    assert old != new and old == pw.shell_digest([b"page v1", b"icon"])
    assert pw.service_worker(old) != pw.service_worker(new)
    assert f"smoothcast-shell-{pw.CACHE_VERSION}-{old}" in pw.service_worker(old)
    assert "-<x>" not in pw.service_worker("<x>")          # only a plain fingerprint reaches the script
    assert pw.service_worker().count("addEventListener('fetch'") == 1


def test_offline_page_asks_an_uncached_address_and_offers_a_retry():
    import portal_pwa
    import pwa_offline
    page = pwa_offline.OFFLINE_HTML.decode()
    assert not pw.cacheable("/manifest.webmanifest")     # the poll always reaches the daemon
    assert "fetch('/manifest.webmanifest',{cache:'no-store'})" in page and "location.reload()" in page
    assert 'id="offlineRetry"' in page and "min-height:44px" in page and 'role="status"' in page
    assert portal_pwa.OFFLINE_HTML is pwa_offline.OFFLINE_HTML
    assert portal_pwa._files()["/sw.js"][0].decode() == pw.service_worker(
        pw.shell_digest(portal_pwa._files()[p][0] for p in ("/offline.html", "/static/icon-192.png", "/static/icon-512.png")))
