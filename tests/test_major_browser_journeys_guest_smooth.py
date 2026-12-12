"""A browser guest joining a headless daemon room gets a smooth, measured experience (#2354, #3756).

The daemon runs as ``sc_core_daemon.py`` in an isolated sandbox (mesh off, loopback only,
non-default port) casting to a ``FakeCastReceiver``; never a real receiver or house mesh.
A real Chromium guest is dialled from 127.0.0.2 through the test-only SOCKS5 relay, so the
daemon ranks it a guest. The guest joins with a name, adds media, plays, pauses, seeks, sets
the volume, sees Up Next update and reloads to rejoin. Every step records the time from the
guest's action to the state it can see. A step over ``SLOW_STEP_SECONDS`` is flagged in the
report; a step over ``HARD_BUDGET_SECONDS``, any page error or HTTP error, or a blank state fails.
The report table is printed (``-s``) and written to ``$SMOOTHCAST_GUEST_LATENCY_REPORT`` if set.
Opt-in: ``SMOOTHCAST_BROWSER_SMOKE=1``.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import headless_e2e as e2e  # noqa: E402
from daemon_isolation import guarded  # noqa: E402
from browser_journeys import OPT_IN, SKIP_REASON  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402
from test_major_browser_journeys_guest_daemon import GUEST_SOURCE, SourceRelay  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SLOW_STEP_SECONDS = 1.0     # flagged in the report
HARD_BUDGET_SECONDS = 8.0   # fails the journey (a hung step, not a busy host)
LOAD_BUDGET_SECONDS = 90.0  # the first LOAD runs ffprobe and an HLS transcode
EXPECTED_HTTP = {"GET /api/session -> 401", "GET /api/mesh -> 503"}
TRACKS = ("Alpha Song", "Beta Tune")

# Observe the real application's single body read. Chromium's debugging
# protocol does not guarantee retention of finished response bodies.
COVER_BODY_OBSERVER = r"""
(() => {
    const original = Response.prototype.json;
    const originalFetch = window.fetch;
    const ids = new WeakMap();
    window.fetch = function(input, init) {
        const url = new URL(input instanceof Request ? input.url : input, location.href);
        const method = init?.method || (input instanceof Request ? input.method : "GET");
        if (method.toUpperCase() !== "POST" || url.origin !== location.origin ||
            url.pathname !== "/api/cover") return originalFetch.apply(this, arguments);
        const request = new Request(input, init);
        const key = "__sc_test_cover_sequence";
        const id = String(Number(sessionStorage.getItem(key) || "0") + 1);
        sessionStorage.setItem(key, id);
        request.headers.set("X-SC-Test-Cover-ID", id);
        return originalFetch.call(this, request).then(reply => {
            ids.set(reply, id);
            return reply;
        });
    };
    // The Python page's network counters survive a document reload. So must
    // completed body evidence, including records arriving between checkpoints
    // and navigation. This journal is test-only and same-tab/same-origin.
    const journal = "__sc_test_cover_bodies";
    window.__scCoverBodies = JSON.parse(sessionStorage.getItem(journal) || "[]");
    const persist = () => sessionStorage.setItem(journal, JSON.stringify(window.__scCoverBodies));
    const record = entry => { window.__scCoverBodies.push(entry); persist(); };
    // Capture the old document's sequence at retirement, not at the earlier
    // checkpoint (a poll can start another cover request in that gap).
    window.addEventListener('pagehide', () => {
        sessionStorage.setItem('__sc_test_cover_retired_through',
            sessionStorage.getItem('__sc_test_cover_sequence') || '0');
    });
    window.__scDrainCoverBodies = ids => {
        const drained = new Set(ids);
        window.__scCoverBodies = window.__scCoverBodies.filter(record => !drained.has(record.id));
        persist();
    };
    Response.prototype.json = function(...args) {
        const result = original.apply(this, args);
        const id = ids.get(this);
        if (this.status !== 404 || !id) return result;
        return result.then(body => {
            record({id, body});
            return body;
        }, error => {
            record({id, error:String(error)});
            throw error;
        });
    };
})();
"""


class CoverEvidence:
    """Correlate independent network events by the test's stable wire ID."""

    def __init__(self, problems):
        self.problems = problems
        self.started = set()
        self.misses = set()
        self.seen_misses = set()
        self.finished = set()
        self.failed = {}

    @staticmethod
    def request_id(request):
        return request.headers.get("x-sc-test-cover-id")

    def start(self, request):
        identity = self.request_id(request)
        if identity:
            if identity in self.started:
                self.problems.append(f"duplicate cover request ID: {identity}")
            self.started.add(identity)

    def miss(self, request):
        identity = self.request_id(request)
        if not identity or identity in self.seen_misses:
            self.problems.append(f"POST /api/cover -> 404 invalid evidence ID: {identity!r}")
            return
        self.seen_misses.add(identity)
        self.misses.add(identity)
        if identity in self.failed:
            self.problems.append(f"POST /api/cover -> 404 body failed: {identity}: {self.failed[identity]}")

    def finish(self, request):
        identity = self.request_id(request)
        if identity:
            if identity in self.finished or identity in self.failed:
                self.problems.append(f"duplicate/conflicting cover terminal event: {identity}")
            self.finished.add(identity)

    def fail(self, request):
        identity = self.request_id(request)
        if identity:
            if identity in self.failed or identity in self.finished:
                self.problems.append(f"duplicate/conflicting cover terminal event: {identity}")
            self.failed[identity] = request.failure
            if identity in self.misses:
                self.problems.append(f"POST /api/cover -> 404 body failed: {identity}: {request.failure}")

    def pending_misses(self):
        return self.misses - self.finished - self.failed.keys()

    def finished_misses(self):
        return self.misses & self.finished

    def retired_consumed_misses(self, bodies, retired_through):
        """Native 404 JSON proof when retirement loses transport completion.

        Headers may already have been observed. The page's native json()
        resolved successfully for this exact wire ID and status, so a
        retired-document ERR_ABORTED without requestfinished is not evidence
        of a failed body. Missing/malformed JSON and all other failures stay red.
        """
        return {
            record['id'] for record in bodies
            if record == {'id': record['id'], 'body': {'ok': False, 'error': 'No cover art'}}
            and record['id'] in self.started
            and record['id'].isdecimal()
            and int(record['id']) <= retired_through
            and record['id'] not in self.finished
            and self.failed.get(record['id']) == 'net::ERR_ABORTED'
        }

    def reconcile_retired(self, bodies, retired_through):
        """Discharge only provisional diagnostics with positive native proof."""
        retired = self.retired_consumed_misses(bodies, retired_through)
        for identity in retired:
            diagnostic = f"POST /api/cover -> 404 body failed: {identity}: net::ERR_ABORTED"
            # Never remove duplicate/conflicting-terminal-event diagnostics.
            # A duplicate body-failure diagnostic also remains a failure.
            if self.problems.count(diagnostic) == 1:
                self.problems.remove(diagnostic)
        return retired

    def acknowledge(self, ids):
        self.misses.difference_update(ids)


class Steps:
    """Per-step latency from the guest's action to the state it can see."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, float]] = []

    def measure(self, name: str, started: float, *, hard: float = HARD_BUDGET_SECONDS) -> float:
        elapsed = time.monotonic() - started
        self.rows.append((name, elapsed))
        assert elapsed <= hard, f"step '{name}' took {elapsed:.2f}s (budget {hard:.0f}s)"
        return elapsed

    def table(self) -> str:
        lines = [f"{'step':<44}{'seconds':>9}  flag"]
        lines += [f"{n:<44}{s:>9.3f}  {'SLOW' if s > SLOW_STEP_SECONDS else ''}" for n, s in self.rows]
        return "\n".join(lines)


def _wait(page, expression: str, arg=None, timeout: float = HARD_BUDGET_SECONDS) -> None:
    page.wait_for_function(expression, arg=arg, timeout=timeout * 1000, polling=50)


def _text(page, selector: str) -> str:
    return page.locator(selector).inner_text().strip()


def test_browser_guest_joins_a_daemon_room_and_every_step_is_quick_and_clean():
    from playwright.sync_api import sync_playwright

    sandbox = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    receiver.slow_segments(8.0)  # the item stays on the TV long enough to be controlled
    music = sandbox.home / "Music"
    music.mkdir()
    for index, name in enumerate(TRACKS):  # different lengths: identical files are one item
        e2e.tiny_wav(music / f"{name}.wav", 90.0 + index)
    proc = sandbox.start_service(receiver.port)
    relay = None
    steps, problems, setup_notes = Steps(), [], []
    t0 = time.monotonic()
    try:
        assert e2e.wait_for_socket(sandbox, proc, timeout=60), "daemon did not come up"
        port = sandbox.portal_port
        origin = f"http://127.0.0.1:{port}"
        host = e2e.PortalClient(port)
        host.login("Host")
        # Setup, not a guest step: a daemon only just ready may answer its first command 503.
        for attempt in range(3):
            started = time.monotonic()
            status, answer, _ = host.request("POST", "/api/update", {
                "action": "folders", "op": "library_add", "path": str(music)})
            if status == 200 or (setup_notes and status == 400 and "already a folder" in str(answer.get("error"))):
                status = 200  # an earlier 503 attempt did apply (observed under load)
                break
            setup_notes.append(f"library_add attempt {attempt + 1}: {status} {answer.get('error')}"
                               f" after {time.monotonic() - started:.1f}s")
        assert status == 200, (answer, setup_notes)
        relay = SourceRelay(("127.0.0.1", port), GUEST_SOURCE)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True, args=["--disable-background-networking"],
                proxy={"server": f"socks5://127.0.0.1:{relay.port}", "bypass": "<-loopback>"})
            try:
                context = browser.new_context(viewport={"width": 420, "height": 860}, service_workers="block")
                page = context.new_page()
                page.add_init_script(COVER_BODY_OBSERVER)
                page.on("pageerror", lambda exc: problems.append(f"page error: {exc}"))

                def dialog(box):
                    # Playing to a TV asks the guest first; answer that one question, flag any other.
                    if box.type == "confirm" and box.message.startswith("Play this media on "):
                        box.accept()
                    else:
                        problems.append(f"unexpected dialog: {box.message}")
                        box.dismiss()
                page.on("dialog", dialog)

                cover = CoverEvidence(problems)

                def response(reply):
                    line = f"{reply.request.method} {reply.url[len(origin):].split('?')[0]} -> {reply.status}"
                    if line == "POST /api/cover -> 404":
                        # Response events mean headers, not a completed body.
                        # Never call response.json()/text() from this event.
                        cover.miss(reply.request)
                        return
                    if reply.status >= 400 and line not in EXPECTED_HTTP:
                        problems.append(f"{line} sent={(reply.request.post_data or '')[:200]!r}"
                                        f" at +{time.monotonic() - t0:.1f}s")

                def check_cover_misses():
                    # Require native JSON consumption plus network completion,
                    # or the narrowly proven retired-document observer discrepancy.
                    # Never read a retired CDP response body.
                    deadline = time.monotonic() + HARD_BUDGET_SECONDS
                    while True:
                        bodies = page.evaluate("window.__scCoverBodies")
                        ids = {record["id"] for record in bodies}
                        assert len(ids) == len(bodies), f"duplicate cover JSON evidence: {bodies!r}"
                        pending = cover.pending_misses()
                        finished = cover.finished_misses()
                        retired_through = int(page.evaluate(
                            "sessionStorage.getItem('__sc_test_cover_retired_through') || '0'"))
                        retired = cover.retired_consumed_misses(bodies, retired_through)
                        if not pending and ids == finished | retired:
                            if retired:
                                cover.reconcile_retired(bodies, retired_through)
                                setup_notes.append(f'cover: native 404 JSON survived retired observer abort {sorted(retired)}')
                            break
                        assert time.monotonic() < deadline, (
                            f"cover 404 evidence incomplete: pending {sorted(pending)}, "
                            f"finished IDs {sorted(finished)}, consumed IDs {sorted(ids)}, "
                            f"started {sorted(cover.started)}, misses {sorted(cover.misses)}, "
                            f"terminal {sorted(cover.finished)}, failed {cover.failed}, "
                            f"retired through {retired_through}, proven retired {sorted(retired)}, problems {problems}")
                        page.wait_for_timeout(50)
                    for record in bodies:
                        if record != {"id": record["id"], "body": {"ok": False, "error": "No cover art"}}:
                            problems.append(f"POST /api/cover -> 404 unexpected body: {record!r}")
                    page.evaluate("(ids) => window.__scDrainCoverBodies(ids)", sorted(ids))
                    cover.acknowledge(ids)

                context.on("request", cover.start)
                context.on("response", response)
                context.on("requestfinished", cover.finish)
                context.on("requestfailed", cover.fail)
                seek_posts: list[int] = []
                page.on("response", lambda r: seek_posts.append(r.status) if (
                    r.url.endswith("/api/action") and '"seek' in (r.request.post_data or "")) else None)

                page.route(lambda url: not url.startswith(origin + "/"), lambda route: route.abort())

                # 1. Join with a name: first status, then a non-blank Now Playing.
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#pin").fill(e2e.PIN)
                page.locator("#name").fill("Ann")
                started = time.monotonic()
                with page.expect_response(lambda r: r.url.endswith("/api/status") and r.status == 200,
                                          timeout=HARD_BUDGET_SECONDS * 1000):
                    page.locator("#loginForm button").click()
                steps.measure("join -> first /api/status", started)
                _wait(page, "() => document.getElementById('title').textContent.trim() !== ''"
                            " && document.getElementById('state').textContent.trim() !== '—'")
                steps.measure("join -> Now Playing shown (no blank)", started)
                relay_seen = relay.connections
                assert relay_seen > 0, "the guest did not go through the 127.0.0.2 relay"
                assert json.loads(page.evaluate(
                    "async () => JSON.stringify(await (await fetch('/api/session')).json())"))["room"]["can_rename"] is False

                # 2. Add media (the host's folder scan may still be running).
                page.locator('nav a[href="#mediaPanel"]').first.click()
                add = page.locator(f"#mediaList button[aria-label='Add {TRACKS[0]} to Up Next']")
                started = time.monotonic()
                add.wait_for(timeout=60000)
                steps.measure("Media tab -> library listed", started, hard=60.0)
                started = time.monotonic()
                add.click()
                page.locator('nav a[href="#queuePanel"]').first.click()
                _wait(page, "(t) => document.getElementById('queuePanel').innerText.includes(t)", TRACKS[0])
                steps.measure("add media -> Up Next shows it", started)
                page.locator('nav a[href="#mediaPanel"]').first.click()
                started = time.monotonic()
                second = page.locator(f"#mediaList button[aria-label='Add {TRACKS[1]} to Up Next']")
                try:
                    second.wait_for(timeout=HARD_BUDGET_SECONDS * 1000)
                except Exception:
                    raise AssertionError("no Add button for the 2nd track; Media shows: "
                                         + page.locator("#mediaPanel").inner_text()[:600]) from None
                second.click()
                page.locator('nav a[href="#queuePanel"]').first.click()
                _wait(page, "(t) => document.getElementById('queuePanel').innerText.includes(t)", TRACKS[1])
                steps.measure("add 2nd media -> Up Next shows both", started)

                # 3. Play: the TV receives a LOAD and the guest sees the track.
                page.locator('nav a[href="#homePanel"]').first.click()
                play = page.locator('#homePanel [data-action="play_pause"]')
                _wait(page, "() => !document.querySelector('#homePanel [data-action=play_pause]').disabled")
                before = receiver._content_id
                started = time.monotonic()
                play.click()
                seen: list[tuple[float, str]] = []  # what the guest sees as the TV loads
                loaded = None
                while time.monotonic() - started < LOAD_BUDGET_SECONDS:
                    now = round(time.monotonic() - started, 2)
                    look = f"{_text(page, '#state')} | {_text(page, '#title')}"
                    if not seen or seen[-1][1] != look:
                        seen.append((now, look))
                    if loaded is None and receiver._content_id != before:
                        loaded = now
                        steps.rows.append(("play -> TV receives LOAD", loaded))
                    if loaded is not None and re.match(r"playing", look, re.I):
                        break
                    page.wait_for_timeout(100)
                setup_notes.append("play: guest saw " + "; ".join(f"{t}s '{v}'" for t, v in seen))
                assert loaded is not None and ".m3u8" in receiver._content_id, f"the TV got no LOAD: {seen}"
                steps.measure("play -> guest sees Playing + title", started, hard=LOAD_BUDGET_SECONDS)
                assert TRACKS[0].split()[0] in _text(page, "#title"), seen
                _wait(page, "() => !document.getElementById('seek').disabled", timeout=LOAD_BUDGET_SECONDS)

                # 4. Pause then resume: the control's own label flips.
                started = time.monotonic()
                play.click()
                _wait(page, "() => (document.querySelector('#homePanel [data-action=play_pause]').title||'')"
                            ".toLowerCase().startsWith('play') || /paus/i.test(document.getElementById('state').textContent)")
                steps.measure("pause -> state shows paused", started)
                paused_state = _text(page, "#state")
                assert paused_state and paused_state != "—", "blank state after pause"
                started = time.monotonic()
                play.click()
                _wait(page, "(s) => document.getElementById('state').textContent.trim() !== s", paused_state)
                steps.measure("resume -> state changes back", started)

                # 5. Seek forward ten seconds: the elapsed clock moves.
                page.locator("#npFine > summary").click()
                elapsed_before = _text(page, "#elapsed")
                started = time.monotonic()
                page.locator("#seekForwardTen").click()
                _wait(page, "(b) => document.getElementById('elapsed').textContent.trim() !== b", elapsed_before)
                assert seek_posts and seek_posts[-1] == 202, f"the daemon refused the guest's seek: {seek_posts}"
                steps.measure("seek +10 s -> elapsed moves", started)

                # 6. Volume: the readout follows the slider.
                started = time.monotonic()
                page.locator("#volume").fill("37")
                _wait(page, "() => document.getElementById('volumeText').textContent.includes('37')")
                steps.measure("volume 37 -> readout shows 37", started)

                # Read before navigation releases Chromium's old response bodies.
                check_cover_misses()

                # 7. Reload and rejoin: the room is back, not blank, still the same track.
                started = time.monotonic()
                with page.expect_response(lambda r: r.url.endswith("/api/status") and r.status == 200,
                                          timeout=HARD_BUDGET_SECONDS * 1000):
                    page.reload(wait_until="domcontentloaded")
                    if page.locator("#pin").is_visible():  # the session did not survive the reload
                        page.locator("#pin").fill(e2e.PIN)
                        page.locator("#name").fill("Ann")
                        page.locator("#loginForm button").click()
                steps.measure("reload -> first /api/status", started)
                _wait(page, "(t) => document.getElementById('title').textContent.includes(t)", TRACKS[0].split()[0])
                steps.measure("reload -> same track shown", started)
                _wait(page, "(v) => document.getElementById('volumeText').textContent.includes(v)", "37")
                steps.measure("reload -> volume restored", started)
                page.locator('nav a[href="#queuePanel"]').first.click()
                _wait(page, "(t) => document.getElementById('queuePanel').innerText.includes(t)", TRACKS[1])
                steps.measure("reload -> Up Next intact", started)
                check_cover_misses()
            finally:
                browser.close()
    finally:
        print("\n" + steps.table() + ("\n" + "\n".join(setup_notes) if setup_notes else ""))
        report = os.environ.get("SMOOTHCAST_GUEST_LATENCY_REPORT")
        if report:
            Path(report).write_text(json.dumps(
                {"slow_threshold_s": SLOW_STEP_SECONDS,
                 "steps": [{"step": n, "seconds": round(s, 3), "slow": s > SLOW_STEP_SECONDS} for n, s in steps.rows],
                 "setup_notes": setup_notes, "problems": problems}, indent=2), encoding="utf-8")
        if relay is not None:
            relay.close()
        e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()
    assert not problems, problems


def test_cover_body_observer_preserves_native_json_result_and_rejection():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.add_init_script(COVER_BODY_OBSERVER)

            wire_ids = []

            def fixture(route):
                if route.request.url.endswith("/api/cover"):
                    wire_ids.append(route.request.headers["x-sc-test-cover-id"])
                    route.fulfill(status=404, content_type="application/json",
                                  body=route.request.post_data or "")
                elif route.request.url == "http://127.0.0.1:8765/":
                    route.fulfill(status=200, content_type="text/html", body="<html></html>")
                else:
                    route.abort()

            page.route("**/*", fixture)
            page.goto("http://127.0.0.1:8765/")
            observed = page.evaluate("""async () => {
                const read = async body => {
                    const r = await fetch("/api/cover", {method:"POST", body});
                    try { return {value:await r.json(), used:r.bodyUsed}; }
                    catch(e) { return {rejected:true, used:r.bodyUsed}; }
                };
                const valid = await read('{"ok":false,"error":"No cover art"}');
                const wrong = await read('{"ok":true}');
                const invalid = await read('not JSON');
                return {valid,wrong,invalid,records:window.__scCoverBodies};
            }""")
            assert observed["valid"] == {"value": {"ok": False, "error": "No cover art"}, "used": True}
            assert observed["wrong"] == {"value": {"ok": True}, "used": True}
            assert observed["invalid"] == {"rejected": True, "used": True}
            assert observed["records"][:2] == [
                {"id": "1", "body": {"ok": False, "error": "No cover art"}},
                {"id": "2", "body": {"ok": True}}]
            assert observed["records"][2]["id"] == "3" and observed["records"][2]["error"]
            assert len(observed["records"]) == 3
            # A completed body in the old document must survive navigation;
            # a checkpoint drains only the records already accounted for.
            page.evaluate("window.__scDrainCoverBodies(['1'])")
            page.reload(wait_until="domcontentloaded")
            assert page.evaluate("window.__scCoverBodies") == observed["records"][1:]
            page.evaluate("""async () => {
                const r = await fetch("/api/cover", {method:"POST",
                    body:'{"ok":false,"error":"No cover art"}'});
                await r.json();
            }""")
            assert page.evaluate("window.__scCoverBodies") == (
                observed["records"][1:] + [{**observed["records"][0], "id": "4"}])
            assert wire_ids == ["1", "2", "3", "4"]
            page.evaluate("window.__scDrainCoverBodies(['2','3','4'])")
            page.reload(wait_until="domcontentloaded")
            assert page.evaluate("window.__scCoverBodies") == []
        finally:
            browser.close()


def test_cover_evidence_correlates_reordered_events_and_distinct_wrappers():
    from types import SimpleNamespace

    def request(identity, failure=None):
        return SimpleNamespace(headers={"x-sc-test-cover-id": identity}, failure=failure)

    problems = []
    evidence = CoverEvidence(problems)
    evidence.start(request("1"))
    evidence.finish(request("1"))
    evidence.miss(request("1"))
    assert evidence.finished_misses() == {"1"}
    assert not evidence.pending_misses()
    assert not problems
    evidence.acknowledge({"1"})
    assert not evidence.finished_misses()
    evidence.miss(request("1"))
    assert problems == ["POST /api/cover -> 404 invalid evidence ID: '1'"]
    problems.clear()

    evidence.start(request("2"))
    evidence.miss(request("2"))
    assert evidence.pending_misses() == {"2"}
    evidence.finish(request("2"))
    assert evidence.finished_misses() == {"2"}
    assert not evidence.pending_misses()
    evidence.start(request("3"))
    evidence.fail(request("3", "net::ERR_ABORTED"))
    evidence.miss(request("3"))
    assert evidence.finished_misses() == {"2"}
    assert problems == ["POST /api/cover -> 404 body failed: 3: net::ERR_ABORTED"]


def test_retired_cover_observer_requires_exact_positive_native_evidence():
    from types import SimpleNamespace

    problems = []
    evidence = CoverEvidence(problems)
    for identity, failure in [('1', 'net::ERR_ABORTED'), ('2', 'net::ERR_ABORTED'),
                              ('3', 'net::ERR_CONNECTION_RESET'), ('4', 'net::ERR_ABORTED'),
                              ('5', 'net::ERR_ABORTED')]:
        request = SimpleNamespace(headers={'x-sc-test-cover-id': identity}, failure=failure)
        evidence.start(request)
        evidence.fail(request)
        if identity == '4':
            evidence.miss(request)  # headers observed before retirement
    valid = {'ok': False, 'error': 'No cover art'}
    bodies = [{'id': identity, 'body': valid} for identity in ['1', '3', '4', '5', '6']]
    bodies.append({'id': '2', 'body': {'ok': True}})
    assert evidence.retired_consumed_misses(bodies, 0) == set()
    assert evidence.retired_consumed_misses(bodies, 4) == {'1', '4'}
    assert evidence.retired_consumed_misses([{'id': '1', 'error': 'aborted'}], 4) == set()
    assert problems == ['POST /api/cover -> 404 body failed: 4: net::ERR_ABORTED']


def test_retired_consumed_cover_reconciles_only_exact_provisional_failure():
    from types import SimpleNamespace

    problems = []
    evidence = CoverEvidence(problems)
    for identity in ("1", "2", "3", "4", "5", "6"):
        request = SimpleNamespace(headers={"x-sc-test-cover-id": identity},
                                  failure="net::ERR_CONNECTION_RESET" if identity == "5" else "net::ERR_ABORTED")
        evidence.start(request)
        evidence.miss(request)
        evidence.fail(request)
    # Duplicate/conflicting terminal events are never discharged.
    evidence.finish(SimpleNamespace(headers={"x-sc-test-cover-id": "6"}))
    valid = {"ok": False, "error": "No cover art"}
    bodies = [{"id": "1", "body": valid}, {"id": "2", "error": "AbortError"},
              {"id": "3", "body": {"ok": True}}, {"id": "4", "body": valid},
              {"id": "5", "body": valid}, {"id": "6", "body": valid}]
    assert evidence.reconcile_retired(bodies, 3) == {"1"}
    assert "POST /api/cover -> 404 body failed: 1: net::ERR_ABORTED" not in problems
    for identity in ("2", "3", "4", "6"):
        assert f"POST /api/cover -> 404 body failed: {identity}: net::ERR_ABORTED" in problems
    assert "POST /api/cover -> 404 body failed: 5: net::ERR_CONNECTION_RESET" in problems
    assert "duplicate/conflicting cover terminal event: 6" in problems
    assert evidence.reconcile_retired(bodies, 3) == {"1"}  # idempotent
