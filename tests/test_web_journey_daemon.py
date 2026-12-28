"""A web-only user journey in a real browser against the served daemon (#2007, #2094).

The headless daemon (``src/sc_core_daemon.py``) runs as a subprocess in an isolated
HOME/XDG sandbox with ``gi`` blocked, bound to loopback on a non-default port, casting to
a ``FakeCastReceiver``. Headless Chromium drives the production web room like a person:

first run / Get started -> add a library folder -> browse Media -> play to the fake TV ->
queue two more -> a guest joins with the PIN and uploads -> the host signs everyone out ->
the daemon restarts and the room resumes.

Every request outside the room origin is aborted and page errors fail the journey. The
real GUI is never launched. Opt-in like the other browser journeys:
``SMOOTHCAST_BROWSER_SMOKE=1``. Separate from the cutover gate
(``test_headless_e2e_fakecast.py``).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
from daemon_isolation import guarded  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                                 reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")]

DAEMON = ROOT / "src" / "sc_core_daemon.py"
FAKE_DEFAULT = "http://127.0.0.1/fake.mp4"  # FakeCastReceiver's content before any LOAD
LOAD_WAIT = 90.0  # first LOAD: ffprobe, HLS transcode and verification on a busy host
# Declared states of a loopback room, not failures: the pre-join session probe and no
# house mesh on loopback, and "this clip has no embedded cover art" (the live poster asks
# per track and 404 is the documented answer, src/portal_cover_route.py).
# Anything else >= 400 fails the journey.
EXPECTED_HTTP = {"GET /api/session -> 401", "GET /api/mesh -> 503", "POST /api/cover -> 404"}
TRACKS = ("Alpha Song", "Beta Tune", "Gamma Beat", "Delta Hum")


def _service(page, seconds):
    """Let ``page`` deliver its queued events for ``seconds``. Sync Playwright services events
    only inside a call, and this waits in the page, so it is a condition-free pump rather than
    a fixed ``wait_for_timeout`` (#6099, #7143)."""
    page.evaluate("ms => new Promise(done => setTimeout(done, ms))", int(seconds * 1000))


def until(check, timeout: float, step: float = 0.5, pump=None):
    """Poll ``check``. ``pump`` is a page: sync Playwright delivers dialog, request and response
    events only inside a Playwright call, so a bare sleep leaves a raised confirm unanswered and
    its replies unrecorded (#6099, #7143)."""
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value or time.monotonic() >= deadline:
            return value
        if pump is not None:
            _service(pump, step)
        else:
            time.sleep(step)


@pytest.fixture
def journey():
    pw_api = pytest.importorskip("playwright.sync_api")
    sandbox = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    receiver.slow_segments(8.0)  # an item stays on the TV long enough to be seen playing
    music = sandbox.home / "Music"
    music.mkdir()
    for index, name in enumerate(TRACKS):
        e2e.tiny_wav(music / f"{name}.wav", 1.0 + index / 10)
    err = sandbox.root / "daemon.err"
    state = {"proc": None}

    def start():
        state["proc"] = subprocess.Popen(
            [sys.executable, str(DAEMON)], cwd=sandbox.root, env={**sandbox.service_env(receiver.port), "PYTHONFAULTHANDLER": "1"},
            stdout=subprocess.DEVNULL, stderr=err.open("ab"), start_new_session=True)
        assert e2e.wait_for_socket(sandbox, state["proc"], 60), err.read_text("utf-8", "replace")[-2000:]

    start()
    origin = f"http://127.0.0.1:{sandbox.portal_port}"
    problems: list[str] = []
    seen_dialogs: list[str] = []
    actions: list[str] = []
    with pw_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])

        def open_page(context, who):
            page = context.new_page()
            page.on("pageerror", lambda exc: problems.append(f"{who} page error: {exc}"))
            # Playing to the TV asks first; the journey answers that one question. Other
            # dialogs are the test's own to handle (it registers its own handler for them).
            def answer(box):
                seen_dialogs.append(f"{box.type}: {box.message[:120]}")
                if box.type == "confirm" and box.message.startswith("Play this media on "):
                    box.accept()
            page.on("dialog", answer)

            def response(reply):
                line = f"{reply.request.method} {reply.url[len(origin):].split('?')[0]} -> {reply.status}"
                if reply.status >= 400 and line not in EXPECTED_HTTP:
                    problems.append(f"{who} {line}")
            page.on("response", response)

            def action_reply(reply):
                if reply.request.method != "GET" and "/api/" in reply.url:
                    try:
                        text = reply.text()[:110]
                    except Exception as exc:  # noqa: BLE001 - diagnostics only
                        text = f"unreadable: {exc}"
                    actions.append(f"{reply.url[len(origin):]} {_body(reply.request, 40)} {reply.status} {text[:60]}")
            page.on("response", action_reply)
            page.on("request", lambda req: actions.append(f"REQ {req.method} {req.url[len(origin):][:30]} {_body(req, 50)}")
                    if req.method != "GET" and "/api/" in req.url else None)
            page.route(lambda url: not url.startswith(origin + "/"), lambda route: route.abort())
            return page

        rig = type("Journey", (), {})()
        rig.sandbox, rig.receiver, rig.origin, rig.browser, rig.err = sandbox, receiver, origin, browser, err
        rig.open_page, rig.problems, rig.restart = open_page, problems, None
        rig.dialogs = seen_dialogs
        rig.proc = lambda: state["proc"]
        rig.actions = actions

        def restart():
            e2e.stop_process(state["proc"])
            start()
        rig.restart = restart
        try:
            yield rig
        finally:
            browser.close()
            e2e.stop_process(state["proc"])
            receiver.stop()
            sandbox.close()


def _portal_probe(origin):
    """Does the portal answer a brand-new connection? (diagnostics only; separates a wedged
    server from requests that were accepted and are waiting on something)."""
    import time
    import urllib.request
    started = time.monotonic()
    try:
        with urllib.request.urlopen(origin + "/", timeout=5) as reply:
            return f"fresh GET / -> {reply.status} in {time.monotonic() - started:.2f}s"
    except Exception as exc:  # noqa: BLE001 - diagnostics only
        return f"fresh GET / failed after {time.monotonic() - started:.2f}s: {exc!r}"


def _thread_stacks(j, limit=3500):
    """Every daemon thread's Python stack (diagnostics only, call once, last).

    SIGABRT makes faulthandler (PYTHONFAULTHANDLER=1 in the daemon's env) dump all threads to
    daemon.err before the process dies; a failing journey has nothing left to lose. This shows
    which thread the stuck play is parked on. POSIX only; elsewhere it says so."""
    proc = j.proc()
    if os.name != "posix" or proc is None:
        return "stacks unavailable here"
    try:
        proc.send_signal(signal.SIGABRT)
        proc.wait(timeout=10)
    except Exception as exc:  # noqa: BLE001 - diagnostics only
        return f"stacks unavailable: {exc!r}"
    text = j.err.read_text("utf-8", "replace")
    at = text.rfind("Fatal Python error: Aborted")
    if at < 0:
        return f"no fault dump; daemon.err tail {text[-600:]!r}"
    return _src_frames(text[at:])[:limit]


def _src_frames(dump: str) -> str:
    """One line per thread, innermost first, keeping only SmoothCast frames (``src/x.py:N fn``).

    A faulthandler dump is mostly stdlib wait frames; the thread that matters is the one parked
    inside our code. Threads with no SmoothCast frame are counted, not listed."""
    import re
    lines, idle = [], 0
    for block in re.split(r"\n\s*\n", dump):
        frames = re.findall(r'File "[^"]*/src/([^"]+)", line (\d+) in (\w+)', block)
        if frames:
            lines.append(" < ".join(f"{name}:{no} {fn}" for name, no, fn in frames[:8]))
        elif "Thread" in block:
            idle += 1
    return " | ".join(lines) + f" | +{idle} threads outside src"


def _stream_records(root, limit=700):
    """Tail of every attempt record and encoder/server log under the sandbox (diagnostics only)."""
    out = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and (path.name in {"outcome.json", "phases.json", "ffmpeg.log", "server.log",
                                              "errors.log", "plan.txt"}):
            try:
                out.append(f"{path.relative_to(root).as_posix()[-60:]}: "
                           f"{path.read_text('utf-8', 'replace')[-limit:]!r}")
            except OSError as exc:
                out.append(f"{path.name}: unreadable {exc}")
    return out[:12] or "none written"


def _body(request, limit):
    """The start of a request body for diagnostics. ``post_data`` decodes UTF-8 and raises on a
    binary upload chunk; an exception in a Playwright listener left that PUT unsent (#9341)."""
    return (request.post_data_buffer or b"")[:limit].decode("utf-8", "replace")


def join(page, origin, pin, name):
    page.goto(origin + "/", wait_until="domcontentloaded")
    page.locator("#pin").wait_for(state="visible", timeout=20000)
    page.locator("#name").fill(name)
    page.locator("#pin").fill(pin)
    page.locator("#loginForm button").first.click()
    page.locator("#playbackHeading").wait_for(state="attached", timeout=20000)


def go(page, tab):
    page.locator("nav a", has_text=tab).first.click()
    time.sleep(1.0)


def endpoint_pin(sandbox):
    path = sandbox.root / "run" / "smoothcast" / "core.json"
    return json.loads(path.read_text()).get("pin") if path.exists() else None


def test_first_run_to_restart_as_a_web_only_user(journey):
    j = journey
    host_ctx = j.browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
    host = j.open_page(host_ctx, "host")

    # 1. First run: the Get started card leads the way.
    join(host, j.origin, e2e.PIN, "Host")
    card = host.locator("#getStarted")
    assert until(card.is_visible, 10), "first run shows no Get started card"
    assert "Add something to play" in card.inner_text()

    # 2. Add a library folder from the computer's own disks.
    go(host, "Settings")
    # Settings shows one section at a time; the folder controls live in "Library and folders".
    host.locator("#settingsJump .settings-jump-links a", has_text="Library and folders").click()
    host.locator("#hostLibraryAdd").click()
    host.locator("#hostFolderBrowser").wait_for(state="visible", timeout=10000)
    host.locator("#hostFolderEntries button", has_text="Music").first.click()
    until(lambda: host.locator("#hostFolderBrowserPath").inner_text().endswith("Music"), 10)
    host.locator("#hostFolderUse").click()
    assert until(lambda: "Music" in host.locator("#hostLibraryList").inner_text(), 10)

    # 3. Media opens where the media is (#3550): music only, so not the empty Video tab.
    go(host, "Media")
    listed = until(lambda: "Alpha Song" in host.locator("#mediaList").inner_text(), 60, 1.0)
    assert listed, "Media did not show the shared music: " + host.locator("#mediaPanel").inner_text()[:400]
    assert host.locator("#mediaTabMusic").get_attribute("aria-selected") == "true"

    # 4. Play to the fake TV (#3553): with nothing queued, Live's Play is disabled and says
    # why; once Up Next has something, the main Play starts it.
    go(host, "Live")
    play = host.locator('#homePanel [data-action="play_pause"]')
    assert until(lambda: play.is_disabled() and "Add something to Up Next" in (play.get_attribute("aria-label") or ""), 10), \
        "an idle, empty room disables Play without saying why"
    go(host, "Media")
    host.locator("#mediaList button[aria-label='Add Alpha Song to Up Next']").click()
    go(host, "Live")
    assert until(play.is_enabled, 10), "Play stays disabled with Up Next queued and nothing playing"
    assert "Press Play to start Up Next" in host.locator("#idleHint").inner_text()
    # The control socket answers before the host's first receiver poll finishes (#6132); until
    # the page knows the TV, Play truthfully has nowhere to go. Wait for the TV, then press Play.
    assert until(lambda: host.evaluate("() => !!(shortcutState && shortcutState.receiver)"), 60, 0.5), \
        "the page never learned which TV to play to; " + host.locator("#homePanel").inner_text()[:300]
    play.click()
    loaded = until(lambda: j.receiver._content_id != FAKE_DEFAULT and j.receiver._content_id, LOAD_WAIT, 1.0, pump=host)
    if not loaded:
        _service(host, 0.5)  # deliver any queued reply so ``actions`` is current
    assert loaded and ".m3u8" in loaded, (
        f"portal {_portal_probe(j.origin)}; stacks {_thread_stacks(j)!r}; stream records {_stream_records(j.sandbox.root)}; " +
        f"the fake TV never received a LOAD; page said {host.locator('#errorDash').inner_text()!r}; dialogs {j.dialogs}; actions {j.actions[-3:]}; daemon log tail {j.err.read_text('utf-8', 'replace')[-1500:]!r}; state "
        f"{host.locator('#state').inner_text(timeout=2000)!r}; "
        f"home {host.locator('#homePanel').inner_text(timeout=2000)[:400]!r}; "
        f"problems {j.problems}")
    go(host, "Live")
    shown = until(lambda: "Alpha" in host.locator("#title").inner_text(), 60, 1.0, pump=host)
    assert shown, (
        f"Live never showed Alpha as now playing; title {host.locator('#title').inner_text()!r}; "
        f"state {host.locator('#state').inner_text(timeout=2000)!r}; "
        f"fake TV content {j.receiver._content_id!r}; dialogs {j.dialogs}; "
        f"actions {j.actions[-4:]}; problems {j.problems}; "
        f"daemon log tail {j.err.read_text('utf-8', 'replace')[-1200:]!r}")

    # 5. Queue two more.
    go(host, "Media")
    for title in ("Beta Tune", "Gamma Beat"):
        host.locator(f"#mediaList button[aria-label='Add {title} to Up Next']").click()
        time.sleep(1.0)
    go(host, "Queue")
    assert until(lambda: all(t in host.locator("#queuePanel").inner_text() for t in ("Beta Tune", "Gamma Beat")), 10)
    # Up Next names them as Media does, never the file name (#3568).
    queue_text = host.locator("#queuePanel").inner_text()
    assert ".wav" not in queue_text, f"Up Next shows raw file names: {queue_text[:300]!r}"
    assert host.locator("#queuePanel button[aria-label='Play Beta Tune now']").count() == 1

    # 6. A guest joins with the PIN and adds an upload.
    guest_ctx = j.browser.new_context(viewport={"width": 420, "height": 860}, service_workers="block")
    guest = j.open_page(guest_ctx, "guest")
    join(guest, j.origin, e2e.PIN, "Gail")
    go(guest, "Queue")
    # The host dedupes by content ("Already on the house library"), and the silent library clips are
    # 1.0 + index/10 s long, so a 1.3 s clip is byte-identical to one of them and would never be sent.
    # Use a length no library clip has, and keep it outside the library folder.
    clip_dir = j.sandbox.root / "guest-device"
    clip_dir.mkdir(exist_ok=True)
    clip = e2e.tiny_wav(clip_dir / "Guest Clip.wav", 2.7)
    guest.locator("#videoFile").set_input_files(str(clip))
    guest.locator("#uploadButton").click()
    # "N% received by host" is a transient progress line a fast loopback transfer replaces within a
    # poll; the page's final success text is "Added to shared Up Next." and the host queue is
    # asserted below, so either proves the upload reached the host.
    received = until(lambda: any(text in guest.locator("#uploadStatus").inner_text()
                                 for text in ("received by host", "Added to shared Up Next")),
                     60, 1.0, pump=guest)
    assert received, (
        f"guest upload never reported received by host; status "
        f"{guest.locator('#uploadStatus').inner_text(timeout=2000)!r}; "
        f"dialogs {j.dialogs}; actions {j.actions[-4:]}; problems {j.problems}; "
        f"daemon log tail {j.err.read_text('utf-8', 'replace')[-1200:]!r}")
    assert until(lambda: "Guest Clip" in host.locator("#queuePanel").inner_text(), 30, 1.0,
                 pump=host), (
        f"host queue never listed Guest Clip: {host.locator('#queuePanel').inner_text()[:400]!r}")

    assert not j.problems, j.problems
    # 7. The host signs everyone out: the guest and the host leave, the PIN changes.
    # Polls already in flight then meet 401s, by design; only the restarted room is checked again.
    # Both controls are where the host sees the people (#3554). Host-only is proven in
    # test_portal_room_access: every browser here is loopback, so the server counts each as the host.
    go(host, "Room")
    assert until(lambda: host.locator("#peopleAccessList button[aria-label='Remove guest Gail']").is_visible(), 10), \
        "Room offers no Remove guest"
    host.on("dialog", lambda dialog: dialog.accept())
    host.locator("#peopleAccessSignOutAll").scroll_into_view_if_needed()
    host.locator("#peopleAccessSignOutAll").click()
    assert until(lambda: host.locator("#pin").is_visible(), 15), "the host stayed signed in"
    guest.reload()
    assert guest.locator("#pin").is_visible(), "the guest stayed signed in"
    new_pin = endpoint_pin(j.sandbox)
    assert new_pin and new_pin != e2e.PIN, "core.json still publishes the signed-out PIN"
    refused = e2e.PortalClient(int(j.origin.rsplit(":", 1)[1]), e2e.PIN).request(
        "POST", "/api/login", {"pin": e2e.PIN, "name": "Late"})[0]
    assert refused != 200, "the signed-out PIN still opens the room"

    # 8. The daemon restarts and the room resumes: Up Next and the library come back.
    host.close(), guest.close()
    j.restart()
    j.problems.clear()
    back = j.open_page(host_ctx, "host after restart")
    join(back, j.origin, endpoint_pin(j.sandbox) or e2e.PIN, "Host")
    go(back, "Queue")
    assert until(lambda: all(t in back.locator("#queuePanel").inner_text() for t in ("Beta Tune", "Gamma Beat")), 20, 1.0), \
        "Up Next did not survive the restart"
    go(back, "Media")
    assert until(lambda: "Alpha Song" in back.locator("#mediaList").inner_text(), 60, 1.0), \
        "the library did not survive the restart"

    assert not j.problems, j.problems


def test_stack_dump_keeps_only_smoothcast_frames_per_thread():
    """The failure message is bounded: stdlib wait frames are dropped, our frames stay."""
    dump = (
        'Fatal Python error: Aborted\n\n'
        'Thread 0x1 (most recent call first):\n'
        '  File "/py/threading.py", line 363 in wait\n'
        '  File "/repo/src/headless_owner.py", line 300 in handle\n'
        '  File "/repo/src/portal_dispatch.py", line 90 in _loop\n\n'
        'Thread 0x2 (most recent call first):\n'
        '  File "/py/threading.py", line 363 in wait\n\n'
        'Current thread 0x3 (most recent call first):\n'
        '  File "/repo/src/portal.py", line 458 in process_request_thread\n')
    out = _src_frames(dump)
    assert "headless_owner.py:300 handle < portal_dispatch.py:90 _loop" in out
    assert "portal.py:458 process_request_thread" in out
    assert "threading.py" not in out and out.endswith("+1 threads outside src")


def test_until_pumps_the_page_instead_of_sleeping_when_given_one():
    """A page given to ``until`` is serviced between polls; without one it just sleeps."""
    class Page:
        waits: list = []

        def evaluate(self, script, ms):
            self.waits.append(ms)

    page = Page()
    calls = iter([False, False, True])
    assert until(lambda: next(calls), 5, 0.25, pump=page) is True
    assert page.waits == [250, 250]
    assert until(lambda: True, 1) is True


def test_request_log_reads_a_binary_upload_body_without_raising():
    """A raising listener stalls the request it was logging, so binary bodies must be readable."""
    class Chunk:
        post_data_buffer = b"RIFF\xa4\x00WAVE"

        @property
        def post_data(self):
            return self.post_data_buffer.decode()

    assert _body(Chunk(), 6) == "RIFF\ufffd\x00"
