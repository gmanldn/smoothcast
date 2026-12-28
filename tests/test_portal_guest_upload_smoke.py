"""Guest upload smoke: real HTTP, real staged bytes, no live desktop/receiver.

Run the HTTP smoke in the normal test lane. Opt into a real headless Chromium
journey with SMOOTHCAST_BROWSER_SMOKE=1 (Playwright + Chromium + FFmpeg).
"""
from __future__ import annotations

import errno
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace
import wave

import pytest

import portal
import portal_uploads
from test_portal import PortalRig, decode


def _audio_bytes() -> bytes:
    """Deterministic, valid PCM WAV, large enough for multiple small chunks."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(8000)
        output.writeframes(b"\x01\x00" * 8000)
    return buffer.getvalue()


@pytest.fixture
def guest_room(tmp_path, monkeypatch):
    # Exercise the production chunk loop without transferring a large film.
    monkeypatch.setattr(portal_uploads, "CHUNK_SIZE", 4096)
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads",
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3),
    )
    rig = PortalRig(uploads)
    rig.server.pin_required = False
    deliveries = []
    original_dispatch = rig.server.dispatch

    def dispatch(action, payload):
        if action == "upload_target":
            return {"receiver": "Test TV", "target_id": "a" * 64, "active": False}
        if action in {"queue_add", "cast_upload"}:
            data = Path(payload["path"]).read_bytes()
            deliveries.append((action, payload["name"], hashlib.sha256(data).hexdigest()))
        return original_dispatch(action, payload)

    rig.server.dispatch = dispatch
    try:
        yield rig, uploads, deliveries
    finally:
        rig.close()
        uploads.close()


def test_guest_cast_target_preflight_and_upload_fence(guest_room):
    rig, uploads, _deliveries = guest_room
    origin = f"http://{rig.host}"
    status, raw, response = rig.request("POST", "/api/login", {"name": "Cast guest", "pin": ""}, origin=origin)
    assert status == 200
    cookie = response["Set-Cookie"].split(";", 1)[0]
    auth = {"cookie": cookie, "csrf": decode(raw)["csrf"], "origin": origin}
    status, raw, _ = rig.request("POST", "/api/uploads/target", {}, **auth)
    assert status == 200 and decode(raw)["receiver"] == "Test TV"
    target = decode(raw)["target_id"]
    status, _, _ = rig.request("POST", "/api/uploads",
                              {"name": "movie.mp4", "size": 32, "queue": False,
                               "cast_target": "b" * 64}, **auth)
    assert status == 409
    status, raw, _ = rig.request("POST", "/api/uploads",
                                {"name": "movie.mp4", "size": 32, "queue": False,
                                 "cast_target": target}, **auth)
    assert status == 201
    assert uploads.cast_target(cookie.split("=", 1)[1], decode(raw)["id"]) == target


def test_guest_upload_http_smoke(guest_room, monkeypatch):
    """Join, authenticate, upload, retry and finalise through the real HTTP API."""
    import streamer

    rig, uploads, deliveries = guest_room
    # Isolate the transport smoke from system codec installation. The opt-in
    # browser smoke below uses the actual FFprobe and generated media.
    monkeypatch.setattr(streamer, "ffprobe", lambda _: SimpleNamespace(
        duration=1.0, audio_streams=[object()], has_video=False, is_audio_only=True))
    data = _audio_bytes()
    status, html, _ = rig.request("GET", "/")
    assert status == 200 and b"Live transfer monitor" in html
    origin = f"http://{rig.host}"
    headers = {"X-SmoothCast-Client-Schema": str(portal.CLIENT_SCHEMA),
               "X-SmoothCast-Client-Build": portal.page_build(),
               "Sec-Fetch-Mode": "cors"}
    status, raw, response = rig.request(
        "POST", "/api/login", {"name": "Smoke guest", "pin": ""},
        origin=origin, extra_headers=headers)
    assert status == 200
    cookie = response["Set-Cookie"].split(";", 1)[0]
    auth = {"cookie": cookie, "csrf": decode(raw)["csrf"], "origin": origin}
    status, raw, _ = rig.request(
        "POST", "/api/uploads", {"name": "smoke.wav", "size": len(data), "queue": False},
        **auth, extra_headers=headers)
    assert status == 201
    created = decode(raw)
    path = "/api/uploads/" + created["id"]
    chunk_size = created["chunk_size"]
    assert chunk_size == 4096 and len(data) > 3 * chunk_size
    for start in range(0, len(data), chunk_size):
        end = min(start + chunk_size, len(data))
        chunk_headers = {**headers, "Content-Range": f"bytes {start}-{end-1}/{len(data)}"}
        if start == chunk_size:
            # Reject a chunk before storage, then consult the authoritative
            # offset exactly as the browser does after an interrupted request.
            def reject_chunk(*_args):
                raise OSError(errno.EIO, "injected smoke fault")

            with monkeypatch.context() as fault:
                fault.setattr(uploads, "append", reject_chunk)
                status, raw, _ = rig.request("PUT", path, data[start:end],
                                             **auth, extra_headers=chunk_headers)
                assert status == 503
                assert "Host could not store" in decode(raw)["error"]
            status, raw, _ = rig.request("GET", path, cookie=cookie, extra_headers=headers)
            assert status == 200 and decode(raw)["received"] == start
        status, raw, _ = rig.request(
            "PUT", path, data[start:end], **auth, extra_headers=chunk_headers,
            content_type="application/octet-stream")
        receipt = decode(raw)
        assert status == 200 and receipt["received"] == end
        assert receipt["size"] == len(data)
        assert "cast_path" not in receipt
        assert receipt["ready_to_cast"] is False
    for _ in range(2):
        status, raw, _ = rig.request("POST", path + "/complete", {"queue": False},
                                     **auth, extra_headers=headers)
        assert status == 202 and decode(raw)["ok"]
    assert deliveries == [("queue_add", "smoke.wav", hashlib.sha256(data).hexdigest())]


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium and FFmpeg")
def test_guest_upload_real_browser_smoke(guest_room, monkeypatch, tmp_path):
    """Actual served HTML, browser file picker, XHR, cookies, UI and real probe."""
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, deliveries = guest_room
    assert shutil.which("ffmpeg") and shutil.which("ffprobe"), "Install FFmpeg first"
    audio = tmp_path / "smoke.wav"
    audio.write_bytes(_audio_bytes())
    video = tmp_path / "smoke.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=12",
        "-t", "2", "-c:v", "mpeg4", "-q:v", "2", str(video),
    ], check=True, timeout=20)
    assert video.stat().st_size > 4096
    original_append = uploads.append
    failed_once = False

    def flaky_append(*args, **kwargs):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise OSError(errno.EIO, "injected first-chunk failure")
        return original_append(*args, **kwargs)

    monkeypatch.setattr(uploads, "append", flaky_append)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--disable-background-networking", "--disable-sync"])
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        dropped_chunks = []

        def disconnect_first_chunk(route):
            if route.request.method == "PUT" and not dropped_chunks:
                dropped_chunks.append(route.request.url)
                route.abort("internetdisconnected")
            else:
                route.continue_()

        # Simulate a browser network drop before the host acknowledges a
        # chunk. The normal offset check and retry must still deliver once.
        page.route("**/api/uploads/*", disconnect_first_chunk)
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            expect(page.locator("#pinRow")).to_be_hidden()
            page.locator("#name").fill("Smoke guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(audio))
            expect(page.locator("#uploadButton")).to_be_enabled()
            page.locator("#uploadButton").click()
            expect(page.locator("#transferDelivery")).to_have_text("Added to Up Next", timeout=20000)
            expect(page.locator("#transferPercent")).to_have_text("100%")
            expect(page.locator("#transferEvents")).to_contain_text("Retry 1 of 4")
            expect(page.locator("#videoFile")).to_have_value("")
            expect(page.locator("#videoFile")).to_be_enabled()
            expect(page.locator("#uploadButton")).to_be_disabled()
            assert failed_once
            assert len(dropped_chunks) == 1
            assert deliveries == [("queue_add", audio.name,
                                   hashlib.sha256(audio.read_bytes()).hexdigest())]

            page.locator('nav a[href="#homePanel"]').first.click()  # Cast now lives on Home
            expect(page.locator("#uploadCastNow")).to_be_visible()
            with page.expect_file_chooser() as chooser:
                page.locator("#uploadCastNow").click()
            chooser.value.set_files(str(video))
            page.locator("#castConfirmYes").click()  # asked in the page, not a native popup (#5510)
            expect(page.locator("#transferDelivery")).to_have_text(
                "Play requested — waiting for the TV or speaker", timeout=20000)
            expect(page.locator("#videoFile")).to_have_value("")
            expect(page.locator("#videoFile")).to_be_enabled()
            expect(page.locator("#uploadButton")).to_be_disabled()
            assert deliveries[-1] == ("cast_upload", video.name,
                                      hashlib.sha256(video.read_bytes()).hexdigest())
            # A tail-index MP4 may be cast early (#7784) from the growing file
            # before the final dispatch; both are this one video.
            assert len(deliveries) in {2, 3}
            assert {d[:2] for d in deliveries[1:]} == {("cast_upload", video.name)}
            assert not errors, errors
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width", [320, 768, 1440])
def test_guest_upload_card_never_overflows_viewport(guest_room, width):
    """#570: Add panel and its actions stay inside 320 px to desktop widths."""
    from playwright.sync_api import expect, sync_playwright

    rig = guest_room[0]
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": 800},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Layout guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            # Compact Queue deliberately hides review controls before selection (#4995).
            with page.expect_file_chooser() as chosen:
                page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_have_attribute("data-review", "idle")
            expect(page.locator("#uploadButton")).to_be_hidden()
            expect(page.locator("#uploadButton")).to_be_disabled()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            chosen.value.set_files({"name": "layout.wav", "mimeType": "audio/wav",
                                    "buffer": _audio_bytes()})
            expect(page.locator("#uploadCard")).to_have_attribute("data-review", "active")
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("layout.wav")
            expect(page.locator("#uploadButton")).to_be_enabled()
            expect(page.locator("#uploadCard")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            for pane, sel in (("#queuePanel", "#uploadCard"), ("#queuePanel", "#uploadButton"),
                              ("#homePanel", "#uploadCastNow")):
                page.locator(f'nav a[href="{pane}"]').first.click()
                expect(page.locator(sel)).to_be_visible()
                box = page.locator(sel).bounding_box()
                assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= width + 0.5, sel
            assert not guest_room[2], "selection and navigation must not deliver media"
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_guest_upload_cancel_mid_transfer_delivers_nothing(guest_room, monkeypatch, tmp_path):
    """#570: Cancel during a slow transfer stops it and nothing reaches the room."""
    import time
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, deliveries = guest_room
    audio = tmp_path / "slow.wav"
    audio.write_bytes(_audio_bytes())
    original_append = uploads.append
    entered = threading.Event()

    def slow_append(*args, **kwargs):
        entered.set()
        time.sleep(4)
        return original_append(*args, **kwargs)

    monkeypatch.setattr(uploads, "append", slow_append)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Cancel guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(audio))
            page.locator("#uploadButton").click()
            for _ in range(100):  # never block Playwright's loop with a threading wait
                if entered.is_set():
                    break
                page.wait_for_timeout(100)
            assert entered.is_set()
            expect(page.locator("#cancelUpload")).to_be_visible()
            page.locator("#cancelUpload").click()
            expect(page.locator("#cancelUpload")).to_be_hidden(timeout=15000)
            expect(page.locator("#uploadStatus")).to_have_text("Upload cancelled")
            expect(page.locator("#uploadButton")).to_have_text("Upload and add")
            expect(page.locator("#videoFile")).to_have_value("")
            assert deliveries == []
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_guest_upload_pause_then_resume_delivers_once(guest_room, monkeypatch, tmp_path):
    """#570: Pause keeps the saved offset, Resume finishes, one delivery, matching bytes."""
    import time
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, deliveries = guest_room
    audio = tmp_path / "pause.wav"
    audio.write_bytes(_audio_bytes())
    original_append = uploads.append
    entered = threading.Event()
    calls = []

    def slow_first_append(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            time.sleep(3)
        return original_append(*args, **kwargs)

    monkeypatch.setattr(uploads, "append", slow_first_append)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Pause guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(audio))
            page.locator("#uploadButton").click()
            for _ in range(100):  # never block Playwright's loop with a threading wait
                if entered.is_set():
                    break
                page.wait_for_timeout(100)
            assert entered.is_set()
            expect(page.locator("#pauseUpload")).to_be_visible()
            page.locator("#pauseUpload").click()
            expect(page.locator("#uploadStatus")).to_contain_text("Paused", timeout=15000)
            expect(page.locator("#uploadButton")).to_contain_text("Resume", timeout=15000)
            expect(page.locator("#uploadButton")).to_be_enabled()
            # Moving the workspace must not reset the in-memory resumable file
            # or hide the only Resume action when another pane is visited.
            page.locator('nav a[href="#mediaPanel"]').first.click()
            expect(page.locator("#uploadCard")).to_be_hidden()
            page.locator('nav a[href="#queuePanel"]').first.click()
            expect(page.locator("#uploadButton")).to_contain_text("Resume")
            expect(page.locator("#uploadButton")).to_be_enabled()
            expect(page.locator("#queueTransferDiagnostics")).to_be_hidden()
            row = page.locator("#queue li.incoming").first
            expect(row).to_be_visible()
            expect(row.locator(".queue-facts")).to_contain_text("Confirmed offset")
            expect(row.locator(".queue-facts")).to_contain_text("Recent activity")
            page.locator("#uploadButton").click()
            expect(page.locator("#transferDelivery")).to_have_text("Added to Up Next", timeout=20000)
            expect(page.locator("#transferPercent")).to_have_text("100%")
            assert deliveries == [("queue_add", audio.name,
                                   hashlib.sha256(audio.read_bytes()).hexdigest())]
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_guest_upload_resumes_after_page_reload(guest_room, monkeypatch, tmp_path):
    """#570: after a reload the guest reselects the same file and Resume finishes once."""
    import threading
    import time
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, deliveries = guest_room
    audio = tmp_path / "reload.wav"
    audio.write_bytes(_audio_bytes())
    original_append = uploads.append
    entered = threading.Event()
    calls = []

    def slow_first_append(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            time.sleep(3)
        return original_append(*args, **kwargs)

    monkeypatch.setattr(uploads, "append", slow_first_append)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Reload guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(audio))
            page.locator("#uploadButton").click()
            for _ in range(100):  # never block Playwright's loop with a threading wait
                if entered.is_set():
                    break
                page.wait_for_timeout(100)
            assert entered.is_set()
            expect(page.locator("#pauseUpload")).to_be_visible()
            page.locator("#pauseUpload").click()
            expect(page.locator("#uploadStatus")).to_contain_text("Paused", timeout=15000)
            expect(page.locator("#uploadButton")).to_contain_text("Resume", timeout=15000)
            expect(page.locator("#uploadButton")).to_be_enabled()
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(audio))
            expect(page.locator("#uploadButton")).to_contain_text("Resume", timeout=15000)
            expect(page.locator("#uploadButton")).to_be_enabled()
            page.locator("#uploadButton").click()
            expect(page.locator("#transferDelivery")).to_have_text("Added to Up Next", timeout=20000)
            expect(page.locator("#transferPercent")).to_have_text("100%")
            assert deliveries == [("queue_add", audio.name,
                                   hashlib.sha256(audio.read_bytes()).hexdigest())]
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_guest_upload_resume_rejects_a_different_file_then_accepts_original(guest_room, monkeypatch, tmp_path):
    """#570: after a reload a different file is refused with guidance; the original then resumes."""
    import threading
    import time
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, deliveries = guest_room
    audio = tmp_path / "mismatch.wav"
    audio.write_bytes(_audio_bytes())
    original_append = uploads.append
    entered = threading.Event()
    calls = []

    def slow_first_append(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            time.sleep(3)
        return original_append(*args, **kwargs)

    monkeypatch.setattr(uploads, "append", slow_first_append)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Mismatch guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(audio))
            page.locator("#uploadButton").click()
            for _ in range(100):  # never block Playwright's loop with a threading wait
                if entered.is_set():
                    break
                page.wait_for_timeout(100)
            assert entered.is_set()
            expect(page.locator("#pauseUpload")).to_be_visible()
            page.locator("#pauseUpload").click()
            expect(page.locator("#uploadStatus")).to_contain_text("Paused", timeout=15000)
            expect(page.locator("#uploadButton")).to_contain_text("Resume", timeout=15000)
            expect(page.locator("#uploadButton")).to_be_enabled()
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#uploadCard")).to_be_visible()
            other = tmp_path / "other.wav"
            other.write_bytes(_audio_bytes() + b"\x00" * 64)
            page.locator("#videoFile").set_input_files(str(other))
            expect(page.locator("#uploadButton")).to_be_enabled(timeout=15000)
            page.locator("#uploadButton").click()
            expect(page.locator("#uploadStatus")).to_contain_text(
                "does not match the original. Choose mismatch.wav to resume.")
            expect(page.locator("#videoFile")).to_have_value("")
            assert deliveries == []
            page.locator("#videoFile").set_input_files(str(audio))
            expect(page.locator("#uploadButton")).to_contain_text("Resume", timeout=15000)
            expect(page.locator("#uploadButton")).to_be_enabled()
            page.locator("#uploadButton").click()
            expect(page.locator("#transferDelivery")).to_have_text("Added to Up Next", timeout=20000)
            expect(page.locator("#transferPercent")).to_have_text("100%")
            assert deliveries == [("queue_add", audio.name,
                                   hashlib.sha256(audio.read_bytes()).hexdigest())]
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_two_phones_upload_at_once_without_crosstalk(guest_room, tmp_path):
    """#570: two guests upload different files concurrently; each is delivered once, bytes intact."""
    from playwright.sync_api import expect, sync_playwright

    rig, _uploads, deliveries = guest_room
    files = {}
    for name, extra in (("phone-a.wav", b""), ("phone-b.wav", b"\x00" * 128)):
        path = tmp_path / name
        path.write_bytes(_audio_bytes() + extra)
        files[name] = path
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        pages = []
        try:
            for guest in ("Phone A", "Phone B"):
                context = browser.new_context(viewport={"width": 390, "height": 844},
                                              service_workers="block")
                page = context.new_page()
                page.set_default_timeout(15000)
                page.route("**/*", lambda route: route.continue_()
                           if route.request.url.startswith(origin + "/") else route.abort())
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill(guest)
                page.locator("#loginForm button").click()
                page.locator("#homeAddToggle").click()
                page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
                expect(page.locator("#uploadCard")).to_be_visible()
                pages.append(page)
            for page, name in zip(pages, files):
                page.locator("#videoFile").set_input_files(str(files[name]))
            for page in pages:
                page.locator("#uploadButton").click()
            for page in pages:
                expect(page.locator("#transferDelivery")).to_have_text(
                    "Added to Up Next", timeout=20000)
            expected = sorted(
                ("queue_add", name, hashlib.sha256(path.read_bytes()).hexdigest())
                for name, path in files.items())
            assert sorted(deliveries) == expected
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_cast_confirm_journey_no_target_and_declined(guest_room, tmp_path):
    """#570: casting with no reachable receiver, or a declined confirm, delivers nothing and guides."""
    from playwright.sync_api import expect, sync_playwright

    rig, _uploads, deliveries = guest_room
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    state = {"target": {}}
    inner = rig.server.dispatch

    def dispatch(action, payload):
        if action == "upload_target":
            return state["target"]
        return inner(action, payload)

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Cast guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(video))
            page.locator("#uploadQueue").uncheck()
            page.locator("#uploadButton").click()
            expect(page.locator("#uploadStatus")).to_contain_text(
                "No reachable casting target. Choose Add to Up Next instead.")
            assert deliveries == [] and dialogs == []
            state["target"] = {"receiver": "Test TV", "target_id": "a" * 64, "active": True}
            page.locator("#videoFile").set_input_files(str(video))
            page.locator("#uploadQueue").uncheck()
            page.locator("#uploadButton").click()
            # The question is asked in the page (#5510): a browser that hides native popups still asks.
            expect(page.locator("#castConfirmHeading")).to_have_text("Cast to Test TV?")
            expect(page.locator("#castConfirmDetail")).to_contain_text("This replaces what is playing now.")
            page.locator("#castConfirmNo").click()
            expect(page.locator("#uploadStatus")).to_contain_text(
                "Not sent. Choose Upload and add to keep it in Up Next.")
            assert dialogs == []
            assert deliveries == []
            expect(page.locator("#uploadQueue")).to_be_checked()
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_cast_target_changes_after_confirm_requires_reconfirmation(guest_room, tmp_path):
    """#570: receiver switched after confirm -> 409 guidance, file kept, nothing delivered."""
    from playwright.sync_api import expect, sync_playwright

    rig, _uploads, deliveries = guest_room
    video = tmp_path / "fence.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    ids = iter(["a" * 64, "b" * 64, "b" * 64])
    inner = rig.server.dispatch

    def dispatch(action, payload):
        if action == "upload_target":
            return {"receiver": "Test TV", "target_id": next(ids), "active": False}
        return inner(action, payload)

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        page.on("dialog", lambda d: d.accept())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Fence guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(video))
            page.locator("#uploadQueue").uncheck()
            page.locator("#uploadButton").click()
            page.locator("#castConfirmYes").click()
            expect(page.locator("#uploadStatus")).to_contain_text(
                "Casting target changed. Confirm the current receiver again.")
            expect(page.locator("#uploadStatus")).to_contain_text("Your files are still selected")
            assert page.evaluate("document.getElementById('videoFile').files.length") == 1
            assert deliveries == []
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_busy_receiver_at_completion_shows_guidance_without_false_success(guest_room, tmp_path):
    """#570: receiver busy when the upload finishes -> clear message, never 'Added'/'playing'."""
    from playwright.sync_api import expect, sync_playwright
    from portal import PortalRequestError

    rig, _uploads, deliveries = guest_room
    video = tmp_path / "busy.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    inner = rig.server.dispatch

    def dispatch(action, payload):
        if action == "upload_target":
            return {"receiver": "Test TV", "target_id": "a" * 64, "active": False}
        if action == "cast_upload":
            raise PortalRequestError(409, "The receiver is busy. Try again in a moment.")
        return inner(action, payload)

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        page.on("dialog", lambda d: d.accept())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Busy guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.locator("#videoFile").set_input_files(str(video))
            page.locator("#uploadQueue").uncheck()
            page.locator("#uploadButton").click()
            page.locator("#castConfirmYes").click()
            expect(page.locator("#uploadStatus")).to_contain_text("receiver is busy", timeout=20000)
            assert "Added to Up Next" not in page.locator("#transferDelivery").inner_text()
            assert deliveries == []
        finally:
            context.close()
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width", [320, 768, 1440])
def test_throttled_upload_progress_cadence_is_steady_and_coalesced(guest_room, monkeypatch, tmp_path, width):
    """#570: slow-link progress stays responsive at phone, tablet and desktop widths."""
    import time
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, deliveries = guest_room
    data = _audio_bytes() + b"\x00" * (200 * 1024)  # ~50 chunks at 4 KiB
    audios = []
    for index in range(5):
        audio = tmp_path / f"cadence-{index}.wav"
        audio.write_bytes(data)
        audios.append(audio)
    original_append = uploads.append

    def throttled(*args, **kwargs):
        time.sleep(0.03)
        return original_append(*args, **kwargs)

    monkeypatch.setattr(uploads, "append", throttled)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": 900},
                                      service_workers="block")
        page = context.new_page()
        page.set_default_timeout(20000)
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        chunk_disconnects = []

        def disconnect_first_chunk(route):
            if route.request.method == "PUT" and not chunk_disconnects:
                chunk_disconnects.append(route.request.url)
                route.abort("internetdisconnected")
            else:
                route.continue_()

        page.route("**/api/uploads/*", disconnect_first_chunk)
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Cadence guest")
            page.locator("#loginForm button").click()
            page.locator("#homeAddToggle").click()
            page.locator("#homeUpload").click()  # Home -> Upload or transfer (#558)
            expect(page.locator("#uploadCard")).to_be_visible()
            page.evaluate("""() => {
                window.__progressTicks = [];
                window.__firstResponses = [];
                window.__lastHeartbeat = performance.now();
                window.__heartbeatDelays = [];
                window.__heartbeat = setInterval(() => {
                    const now = performance.now();
                    window.__heartbeatDelays.push(now - window.__lastHeartbeat - 50);
                    window.__lastHeartbeat = now;
                }, 50);
                new MutationObserver(() => {
                    const now = performance.now();
                    window.__progressTicks.push(now);
                    const stage = document.getElementById('transferStage').textContent;
                    if (stage.includes('Sending to the SmoothCast computer') && window.__clickAt !== null) {
                        window.__firstResponses.push(now - window.__clickAt);
                        window.__clickAt = null;
                    }
                })
                    .observe(document.getElementById('transferPercent'),
                             {childList: true, characterData: true, subtree: true});
                new MutationObserver(() => {
                    const stage = document.getElementById('transferStage').textContent;
                    if (stage.includes('Sending to the SmoothCast computer') && window.__clickAt !== null) {
                        window.__firstResponses.push(performance.now() - window.__clickAt);
                        window.__clickAt = null;
                    }
                }).observe(document.getElementById('transferStage'),
                           {childList: true, characterData: true, subtree: true});
                window.__clickAt = null;
            }""")
            for audio in audios:
                page.locator("#videoFile").set_input_files(str(audio))
                expect(page.locator("#uploadButton")).to_be_enabled()
                page.evaluate("window.__clickAt = performance.now()")
                page.locator("#uploadButton").click()
                expect(page.locator("#transferDelivery")).to_have_text("Added to Up Next", timeout=30000)
            page.evaluate("clearInterval(window.__heartbeat)")
            metrics = page.evaluate("""() => ({
                ticks: window.__progressTicks,
                firstResponses: window.__firstResponses,
                heartbeatDelays: window.__heartbeatDelays
            })""")
        finally:
            context.close()
            browser.close()
    assert len(deliveries) == len(audios) and len(metrics["ticks"]) >= 3
    assert len(chunk_disconnects) == 1, "the first chunk's browser disconnect must recover exactly once"
    assert len(metrics["firstResponses"]) == len(audios), "every upload must expose its first sending response"
    first_responses = sorted(metrics["firstResponses"])
    first_response_p95 = first_responses[min(len(first_responses) - 1, int(0.95 * len(first_responses)))]
    heartbeat_delays = metrics["heartbeatDelays"]
    max_heartbeat_delay = max(heartbeat_delays, default=0)
    # A product stall (synchronous work on the UI thread) repeats across the
    # whole upload; a single scheduler hiccup on a shared host does not. Judge
    # the sustained behaviour and keep a hard ceiling on any one delay.
    slow_heartbeats = [delay for delay in heartbeat_delays if delay >= 250]
    assert max_heartbeat_delay < 1000, "upload must not stall the browser's main thread"
    assert len(slow_heartbeats) <= max(1, len(heartbeat_delays) // 100), \
        "upload must not repeatedly stall the browser's main thread"
    chunks = (len(data) + 4095) // 4096
    assert len(metrics["ticks"]) <= (chunks + 5) * len(audios), "progress must not exceed one repaint per chunk plus bounded stage updates"
    gaps = sorted(b - a for a, b in zip(metrics["ticks"], metrics["ticks"][1:]))
    p95 = gaps[int(0.95 * (len(gaps) - 1))]
    assert p95 < 1000, f"p95 progress gap {p95:.0f} ms at {width}px"
    print(f"#570 width={width}: first-response p95={first_response_p95:.0f} ms; "
          f"progress-gap p95={p95:.0f} ms; heartbeat-max={max_heartbeat_delay:.0f} ms")


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_room_media_delete_converges_across_browsers_and_reload(guest_room, tmp_path):
    """#5470: Delete + confirm in one browser clears the other; reload keeps it gone."""
    import hashlib
    import media_catalogue
    import portal_pool
    import share_ledger as sl
    from playwright.sync_api import expect, sync_playwright

    rig, uploads, _deliveries = guest_room
    upload_id = "d" * 32
    payload = b"room media"
    stored = tmp_path / "uploads" / (upload_id + ".mkv")
    stored.write_bytes(payload)
    uploads._media_catalogue().put(media_catalogue.MediaRecord(
        upload_id, hashlib.sha256(payload).hexdigest(), len(payload),
        "Film.mkv", "published", upload_id))
    ledger = portal_pool.ledger_for(rig.server)
    ledger.note_started(upload_id, "Film.mkv", len(payload), "Alice", "alice")
    ledger.note_complete(upload_id)
    assert sl.entry_id(upload_id)
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        pages = []
        try:
            for name in ("Alice", "Bob"):
                context = browser.new_context(viewport={"width": 390, "height": 844},
                                              service_workers="block")
                page = context.new_page()
                page.set_default_timeout(15000)
                page.route("**/*", lambda route: route.continue_()
                           if route.request.url.startswith(origin + "/") else route.abort())
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill(name)
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#mediaPanel"]').first.click()
                expect(page.locator("#mediaList")).to_contain_text("Film.mkv")
                pages.append(page)
            alice, bob = pages
            delete = bob.locator('#mediaList button[aria-label="Delete Film.mkv from the room"]')
            expect(delete).to_be_visible()
            dialogs = []

            def decline_then_accept(dialog):
                dialogs.append(dialog.message)
                dialog.dismiss() if len(dialogs) == 1 else dialog.accept()

            bob.on("dialog", decline_then_accept)
            delete.click()  # cancelling the confirm keeps the media
            expect(bob.locator("#mediaList")).to_contain_text("Film.mkv")
            assert stored.exists() and len(dialogs) == 1
            assert "for everyone" in dialogs[0]
            delete.click()
            expect(bob.locator("#mediaList")).not_to_contain_text("Film.mkv")
            assert len(dialogs) == 2 and not stored.exists()
            # The other participant converges through the normal refresh, no reload.
            alice.locator('nav a[href="#homePanel"]').first.click()
            alice.locator('nav a[href="#mediaPanel"]').first.click()
            expect(alice.locator("#mediaList")).not_to_contain_text("Film.mkv", timeout=35000)  # converges on the 20 s Media refresh (page reuse #6122)
            for page in pages:
                page.reload(wait_until="domcontentloaded")
                page.locator('nav a[href="#mediaPanel"]').first.click()
                expect(page.locator("#mediaList")).not_to_contain_text("Film.mkv")
        finally:
            browser.close()
