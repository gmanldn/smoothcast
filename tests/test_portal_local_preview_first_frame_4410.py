"""Headless Chromium: local preview first-frame latency and error recovery (#4410).

The portal is replaced by routed synthetic responses, so no receiver, room or
real GUI is involved. The page only contains the local preview panel.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_local_preview

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

ORIGIN = "http://preview.test"
GENERATION = "ab" * 32
STATE = {"queue": [{"id": "q1", "title": "Synthetic", "media_kind": "video"}],
         "active": False}


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required for synthetic media")
    path = tmp_path_factory.mktemp("film") / "film.webm"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=5:duration=2",
                    "-c:v", "libvpx", "-b:v", "100k", "-an", str(path)], check=True, timeout=60)
    return path.read_bytes()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield chromium
        chromium.close()


def _open(browser, stream_body, prepare_status=422):
    page = browser.new_page()
    seen = []

    def route(r):
        url = r.request.url
        seen.append(url)
        if url == ORIGIN + "/":
            return r.fulfill(status=200, content_type="text/html",
                             body="<!doctype html><title>t</title>" + portal_local_preview.panel_html())
        if "/api/media/q1" not in url:
            return r.fulfill(status=404, body="")
        if "prepare=1" in url:
            return r.fulfill(status=prepare_status, content_type="application/json",
                             body='{"error":"Could not prepare local media"}')
        if "generation=" not in url:
            return r.fulfill(status=200, content_type="application/json",
                             body='{"ok":true,"mime":"video/webm","generation":"%s"}' % GENERATION)
        r.fulfill(status=200, content_type="video/webm", body=stream_body)

    page.route("**/*", route)
    page.goto(ORIGIN + "/", wait_until="load")
    page.evaluate("s => scLocalPreview.update(s, 'csrf-token')", STATE)
    return page, seen


def test_first_frame_latency_is_recorded_for_synthetic_media(browser, film):
    page, seen = _open(browser, film)
    try:
        assert page.evaluate("document.getElementById('localPreviewVideo').dataset.firstFrameMs") is None
        page.click("#localPreviewPlay")
        page.wait_for_function("document.getElementById('localPreviewVideo').dataset.firstFrameMs !== undefined",
                               timeout=15000)
        ms = int(page.evaluate("document.getElementById('localPreviewVideo').dataset.firstFrameMs"))
        assert 0 <= ms < 10000
        assert not any("/api/action" in url for url in seen)
    finally:
        page.close()


def test_undecodable_media_recovers_without_stuck_player_or_room_commands(browser):
    page, seen = _open(browser, b"this is not a video" * 50)
    try:
        page.click("#localPreviewPlay")
        page.wait_for_function("!document.getElementById('localPreviewPlay').hidden"
                               " && document.getElementById('localPreviewVideo').hidden", timeout=15000)
        assert any("prepare=1" in url for url in seen), "native decode failure must fall back to preparation"
        assert page.evaluate("document.getElementById('localPreviewVideo').dataset.firstFrameMs") is None
        assert page.evaluate("document.getElementById('localPreviewVideo').hasAttribute('src')") is False
        assert page.evaluate("document.getElementById('localPreviewStatus').textContent").strip()
        assert not page.evaluate("document.getElementById('localPreviewPlay').disabled")
        assert not any("/api/action" in url for url in seen)
    finally:
        page.close()
