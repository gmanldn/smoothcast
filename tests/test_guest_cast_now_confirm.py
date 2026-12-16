"""A guest's "Choose a file to cast" asks in the page and reports progress on Live (#5510).

The native ``window.confirm`` can be suppressed by the browser. It then answers "no"
without appearing, the page silently switched the file to Up Next, and the next tap
uploaded it without casting. The question is now an in-page dialog, the guest stays on
Live, and every transfer status line is repeated beside Now Playing.

The browser tests run the real daemon (``sc_core_daemon.py``) against ``FakeCastReceiver``
on loopback. No real receiver or GUI is involved.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from portal_page_css import CSS  # noqa: E402
from portal_page_upload_js import JS  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional browser dependency
    sync_playwright = None


def _function(name: str) -> str:
    start = JS.index("function " + name + "(")
    return JS[start:JS.index("\nfunction ", start + 1)] if "\nfunction " in JS[start + 1:] else JS[start:]


# -- static contract ------------------------------------------------------------------


def test_cast_now_no_longer_depends_on_a_native_confirm_that_browsers_can_suppress():
    assert "Stream this upload via SmoothCast" not in JS
    handler = JS[JS.index('$("uploadButton").addEventListener("click"'):]
    assert "await askCast(target.receiver," in handler
    assert "window.confirm" not in handler[:handler.index("batchFiles=selected")]


def test_the_question_names_the_target_and_only_the_cast_button_agrees():
    ask = _function("askCast")
    assert 'const question="Cast to "+receiver+"?"' in ask
    assert 'resolve(dialog.returnValue==="cast")' in ask and 'dialog.returnValue=""' in ask
    assert "if(dialog.open)return Promise.resolve(false)" in ask  # never two questions at once
    build = _function("castConfirmDialog")
    assert 'yes.value="cast"' in build and 'no.value=""' in build
    assert '"Cast now"' in build and '"Not now"' in build
    assert "innerHTML" not in build  # file and receiver names are set as text only


def test_a_browser_without_dialog_support_still_gets_asked():
    ask = _function("askCast")
    assert "window.confirm(question" in ask
    assert 'typeof HTMLDialogElement==="undefined"' in _function("castConfirmDialog")


def test_a_declined_cast_is_not_sent_and_says_so():
    handler = JS[JS.index('$("uploadButton").addEventListener("click"'):]
    declined = handler[handler.index("if(!agreed){"):handler.index("batchCastTarget=target.target_id")]
    assert "Not sent." in declined and "return;" in declined
    recheck = handler[handler.index("await askCast("):handler.index("if(!agreed){")]
    assert "csrf!==session" in recheck and "cancelUpload" in recheck  # a stale session never casts


def test_cast_now_keeps_the_guest_on_live_and_only_a_busy_transfer_opens_media():
    start = JS.index('$("uploadCastNow").addEventListener("click"')
    click = JS[start:JS.index('$("videoFile").addEventListener("cancel"', start)]
    busy, go = click.split("quickCastIntent=true;")
    assert 'location.hash="#uploadCard"' in busy and "location.hash" not in go
    assert "beginQuickCastFlow()" in go and go.index("beginQuickCastFlow()") < go.index('$("videoFile").click()')


def test_live_status_is_announced_and_the_outcome_outlives_the_transfer():
    live = _function("quickCastLive")
    assert 'setAttribute("role","status")' in live and 'setAttribute("aria-live","polite")' in live
    assert 'insertAdjacentElement("afterend",node)' in live and "node.hidden=!text" in live
    end = _function("endQuickCastFlow")
    assert "quickCastLive(keepFor>0?quickCastLiveCopy():\"\")" in end  # copied before the flag drops
    finish = _function("finishUpload")
    assert "endQuickCastFlow(pendingUpload||batchFiles?0:30000)" in finish
    # An Up Next choice is not a cast, and a finished cast names its target only while it runs.
    choose = _function("chooseQueueUpload")
    assert choose.index("if(uploading||pendingUpload||batchFiles)") < choose.index("endQuickCastFlow(0)")
    assert choose.index("endQuickCastFlow(0)") < choose.index("quickCastIntent=false")
    assert 'quickCastTarget?"Casting to "+quickCastTarget' in _function("quickCastLiveCopy")
    assert end.index("quickCastLiveCopy()") < end.index('quickCastTarget=""')


def test_host_pacing_is_not_reported_as_a_lost_connection():
    send = _function("sendChunk")
    assert 'error.status===429?"Sending as fast as the host allows…":"Connection interrupted. Retrying…"' in send


def test_dialog_and_live_line_are_styled_with_tokens_and_touch_sized_buttons():
    rules = dict(re.findall(r"(?:^|\n)((?:dialog#castConfirm|#playback #quickCastLive)[^{\n]*)\{([^}]*)\}", CSS))
    assert "min-height:48px" in rules["dialog#castConfirm .actions button"]
    assert "var(--scrim)" in rules["dialog#castConfirm::backdrop"]
    assert "var(--nav-outline)" in rules["dialog#castConfirm"] and "var(--info)" in rules["dialog#castConfirm h2"]
    assert "overflow-wrap:anywhere" in rules["#playback #quickCastLive"]
    assert rules["#playback #quickCastLive[hidden]"] == "display:none"
    for body in rules.values():
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", body), body  # no raw colours


# -- real daemon, fake receiver, real browser -----------------------------------------


needs_browser = pytest.mark.skipif(sync_playwright is None or shutil.which("ffmpeg") is None,
                                   reason="needs Playwright and ffmpeg")


@pytest.fixture(scope="module")
def room():
    """One daemon with a fake Cast receiver and a tiny streamable film."""
    import test_headless_e2e_fakecast as daemon

    service = daemon.Service()
    try:
        service.spawn()
        assert service.ready(), service.stderr()
        film = service.sandbox.media / "Holiday film.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10", "-f", "lavfi",
             "-i", "sine", "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-movflags", "+faststart", str(film)], check=True, timeout=60)
        service.film, service.pin = film, daemon.e2e.PIN
        service.origin = f"http://127.0.0.1:{service.sandbox.portal_port}"
        yield service
    finally:
        service.close()


class Guest:
    def __init__(self, playwright, room, *, name: str, native_confirm: str | None = "false", width: int = 390):
        self.room = room
        try:
            self.browser = playwright.chromium.launch(headless=True)
        except Exception as error:  # noqa: BLE001 - no Chromium installed on this host
            pytest.skip(f"Playwright Chromium is not installed: {error}")
        context = self.browser.new_context(viewport={"width": width, "height": 800}, service_workers="block")
        self.page = page = context.new_page()
        page.set_default_timeout(15000)
        if native_confirm is not None:
            # A browser that suppresses native dialogs: confirm() answers without showing.
            page.add_init_script(f"window.nativeConfirms=0;window.confirm=()=>{{window.nativeConfirms++;return {native_confirm}}}")
        self.errors: list[str] = []
        self.native_dialogs: list[str] = []
        self.requests: list[tuple[str, str]] = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("dialog", lambda dialog: (self.native_dialogs.append(dialog.message), dialog.dismiss()))
        page.on("request", lambda request: self.requests.append(
            (request.method, request.url.replace(room.origin, ""))) if "/api/uploads" in request.url else None)
        page.goto(room.origin + "/", wait_until="domcontentloaded")
        if page.locator("#pin").is_visible():
            page.locator("#pin").fill(room.pin)
        page.locator("#name").fill(name)
        page.locator("#loginForm button").click()
        page.locator("#uploadCastNow").wait_for(state="visible")

    def choose(self, path: Path) -> None:
        with self.page.expect_file_chooser() as chooser:
            self.page.locator("#uploadCastNow").click()
        chooser.value.set_files(str(path))

    def created_uploads(self) -> int:
        return sum(1 for method, url in self.requests if method == "POST" and url == "/api/uploads")

    def live(self) -> str:
        return self.page.locator("#quickCastLive").text_content() or ""

    def close(self) -> None:
        self.browser.close()


def _until(condition, timeout: float = 60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    return condition()


def _stop(room) -> None:
    room.api("stop", timeout=75.0)
    _until(lambda: room.status()["room"]["playback"]["status"] == "idle", 30)


@needs_browser
@pytest.mark.integration
def test_guest_is_asked_in_the_page_then_the_file_casts_even_when_native_dialogs_are_suppressed(room):
    loads = len(room.calls("LOAD"))
    with sync_playwright() as playwright:
        guest = Guest(playwright, room, name="Ann", native_confirm="false")
        try:
            page = guest.page
            guest.choose(room.film)
            page.locator("#castConfirm[open]").wait_for()
            receiver = page.evaluate("()=>shortcutState.receiver")
            assert page.locator("#castConfirmHeading").text_content() == f"Cast to {receiver}?"
            assert "Holiday film.mp4" in page.locator("#castConfirmDetail").text_content()
            assert page.evaluate("document.activeElement.id") == "castConfirmYes"
            assert page.evaluate("location.hash") in ("", "#homePanel")  # still on Live
            # Nothing is sent, and the TV is untouched, until the guest answers.
            time.sleep(0.5)
            assert guest.created_uploads() == 0 and len(room.calls("LOAD")) == loads
            # Observe each Live status mutation. Sampling through guest.live()
            # after room.status() can miss short, valid progress updates when
            # the fake receiver accepts a tiny upload quickly.
            page.evaluate("""() => {
              window.quickCastStatusHistory = [];
              const playback = document.getElementById("playback");
              window.quickCastStatusObserver = new MutationObserver(() => {
                const text = document.getElementById("quickCastLive")?.textContent.trim();
                const history = window.quickCastStatusHistory;
                if (text && history[history.length - 1] !== text) history.push(text);
              });
              window.quickCastStatusObserver.observe(playback,
                {childList:true, characterData:true, subtree:true});
            }""")
            owners: set = set()  # sampled while it runs: a short clip can finish before a late look
            page.locator("#castConfirmYes").click()

            def cast_started():
                state = room.status()["room"]["playback"]
                if state["status"] != "idle":
                    owners.add(state["owner"])
                text = guest.live()
                return len(room.calls("LOAD")) > loads and "waiting for the TV" in text

            assert _until(cast_started), (page.evaluate("window.quickCastStatusHistory"), room.failure())
            seen = page.evaluate("window.quickCastStatusHistory")
            assert len(room.calls("LOAD")) == loads + 1
            assert page.evaluate("location.hash") in ("", "#homePanel")
            assert page.locator("#quickCastLive").is_visible() and page.locator("#uploadCastNow").is_visible()
            # The pre-confirm "Checking the TV or speaker…" may still be on Live when the observer
            # records its first mutation; every status after it must name the receiver.
            progress = [text for text in seen if not text.startswith("Checking the TV or speaker")]
            assert all(text.startswith(f"Casting to {receiver} · ") for text in progress), seen
            assert len(progress) >= 3, seen  # checking, sending, outcome: never a silent wait
            assert page.evaluate("window.nativeConfirms") == 0 and not guest.native_dialogs
            assert not page.locator("#uploadQueue").is_checked()  # never silently turned into Up Next
            assert owners == {"core"}, owners
            assert not guest.errors, guest.errors
        finally:
            guest.close()
            _stop(room)


@needs_browser
@pytest.mark.integration
@pytest.mark.parametrize("answer", ["button", "escape"])
def test_declining_sends_nothing_and_leaves_the_tv_alone(room, answer):
    loads = len(room.calls("LOAD"))
    queued = len(room.status()["room"]["queue"]["items"])
    with sync_playwright() as playwright:
        # Here the native confirm would say yes: the in-page answer alone must decide.
        guest = Guest(playwright, room, name="Bob", native_confirm="true")
        try:
            page = guest.page
            guest.choose(room.film)
            page.locator("#castConfirm[open]").wait_for()
            if answer == "button":
                page.locator("#castConfirmNo").click()
            else:
                page.keyboard.press("Escape")
            page.locator("#castConfirm:not([open])").wait_for(state="attached")
            assert _until(lambda: "Not sent." in (page.locator("#uploadStatus").text_content() or ""), 10)
            time.sleep(1.0)
            assert guest.created_uploads() == 0
            assert len(room.calls("LOAD")) == loads
            assert len(room.status()["room"]["queue"]["items"]) == queued
            assert page.evaluate("window.nativeConfirms") == 0
            assert not guest.errors, guest.errors
        finally:
            guest.close()


@needs_browser
@pytest.mark.integration
def test_the_question_fits_a_small_phone_and_both_answers_are_touch_sized(room):
    with sync_playwright() as playwright:
        guest = Guest(playwright, room, name="Cy", width=320)
        try:
            page = guest.page
            guest.choose(room.film)
            page.locator("#castConfirm[open]").wait_for()
            box = page.locator("#castConfirm").bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= 320.5
            for ident in ("castConfirmYes", "castConfirmNo"):
                button = page.locator("#" + ident).bounding_box()
                assert button["height"] >= 44 and button["width"] >= 100, (ident, button)
                assert button["x"] >= box["x"] and button["x"] + button["width"] <= box["x"] + box["width"] + 0.5
            # The dialog is modal: the page behind cannot start a second transfer.
            assert page.evaluate("document.querySelector('#castConfirm').matches(':modal')")
            page.locator("#castConfirmNo").click()
        finally:
            guest.close()


# -- the film starts on the TV while the rest of it is still uploading ----------------


@pytest.fixture(scope="module")
def long_film(room) -> Path:
    """A 24 s, ~39 MB film with its index at the front, big enough to start early."""
    film = room.sandbox.media / "Long film.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25", "-f", "lavfi",
         "-i", "sine", "-t", "24", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "13M",
         "-minrate", "13M", "-maxrate", "13M", "-bufsize", "13M", "-x264-params", "nal-hrd=cbr",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(film)],
        check=True, timeout=120)
    assert film.stat().st_size > 34 * 1024 * 1024
    return film


def _slow_uplink(guest: Guest, bytes_per_second: int = 1_200_000) -> None:
    session = guest.page.context.new_cdp_session(guest.page)
    session.send("Network.enable")
    session.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": bytes_per_second})


def _completed(guest: Guest) -> bool:
    guest.live()  # talking to the page is what delivers its pending request events
    return any(method == "POST" and url.endswith("/complete") for method, url in guest.requests)


def _stream_seconds(load: dict) -> float:
    """Total media time the cast's finished HLS playlist offers the receiver."""
    import urllib.request

    url = load["media"]["contentId"]
    assert url.startswith("http://127.0.0.1:"), url

    def finished():
        body = urllib.request.urlopen(url, timeout=5).read().decode()  # noqa: S310 - loopback only
        return body if "#EXT-X-ENDLIST" in body else None

    body = _until(finished, 90)
    assert body, "the cast's stream never finished"
    return sum(float(line.split(":", 1)[1].split(",")[0]) for line in body.splitlines()
               if line.startswith("#EXTINF"))


@needs_browser
@pytest.mark.integration
def test_a_film_starts_on_the_tv_while_it_is_still_uploading_and_plays_to_its_end(room, long_film):
    loads = len(room.calls("LOAD"))
    with sync_playwright() as playwright:
        guest = Guest(playwright, room, name="Dee")
        try:
            _slow_uplink(guest)
            guest.choose(long_film)
            guest.page.locator("#castConfirmYes").click()
            seen: list[str] = []

            def started():
                text = guest.live()
                if text and (not seen or seen[-1] != text):
                    seen.append(text)
                return len(room.calls("LOAD")) > loads

            assert _until(started, 90), (seen[-3:], room.failure())
            # The TV was asked while bytes were still on their way: not after the whole upload.
            assert not _completed(guest), (
                f"the cast waited for the whole upload; saw {seen[-3:]}; "
                f"upload requests {[r for r in guest.requests][-6:]}")
            assert any("Starting on the TV or speaker now" in text for text in seen), seen[-3:]
            assert any("It starts as soon as enough has arrived" in text for text in seen), seen[:3]
            assert _until(lambda: _completed(guest), 90)
            assert _until(lambda: "waiting for the TV" in guest.live(), 30), guest.live()
            time.sleep(3.0)
            # One start, and the stream is the whole film, not the part that had arrived.
            assert len(room.calls("LOAD")) == loads + 1
            assert _stream_seconds(room.calls("LOAD")[-1]) >= 23.0
            playback = room.status()["room"]["playback"]
            assert playback["owner"] == "core" and playback["status"] != "idle"
            assert not guest.errors, guest.errors
        finally:
            guest.close()
            _stop(room)


@needs_browser
@pytest.mark.integration
def test_a_tv_that_refuses_the_early_start_still_gets_the_finished_film_once(room, long_film):
    loads = len(room.calls("LOAD"))
    room.receiver.error_command("LOAD", "fake refusal")
    with sync_playwright() as playwright:
        guest = Guest(playwright, room, name="Eve")
        try:
            _slow_uplink(guest)
            guest.choose(long_film)
            guest.page.locator("#castConfirmYes").click()
            assert _until(lambda: len(room.calls("LOAD")) > loads, 90), room.failure()
            room.receiver.command_errors.pop("LOAD", None)  # only the early start is refused
            assert _until(lambda: _completed(guest), 90)
            # The refusal is known only after the receiver-confirmation window; the daemon
            # then casts the finished upload itself, because its completion was already answered.
            assert _until(lambda: len(room.calls("LOAD")) > loads + 1, 120), room.failure()
            assert _stream_seconds(room.calls("LOAD")[-1]) >= 23.0
            playing = _until(lambda: (state := room.status()["room"]["playback"])["status"] != "idle" and state, 30)
            assert playing and playing["owner"] == "core"
            time.sleep(3.0)
            assert len(room.calls("LOAD")) == loads + 2  # once: no retry loop
            assert not guest.errors, guest.errors
        finally:
            room.receiver.command_errors.pop("LOAD", None)
            guest.close()
            _stop(room)
