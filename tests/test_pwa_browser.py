"""Real headless-Chromium checks of the installable web app (#341, #2007).

Loopback http://127.0.0.1 is a secure context, so the daemon's own page must register the
shell worker, never cache private routes, and offer an install button when the browser
fires ``beforeinstallprompt``. Run: ``SMOOTHCAST_BROWSER_SMOKE=1 python3 -m pytest tests/test_pwa_browser.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium
import pwa_manifest

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


@pytest.fixture
def room():
    r = Room(["/private/pwa/track.mp3"])
    yield r
    r.close()


def test_loopback_page_registers_the_shell_worker_and_caches_only_the_shell(room):
    with chromium() as browser:
        context = browser.new_context()           # service workers allowed, unlike Guest
        page = context.new_page()
        page.goto(room.origin + "/", wait_until="load")
        scope = page.evaluate("navigator.serviceWorker.ready.then(r => r.scope)")
        assert scope == room.origin + "/"
        page.evaluate("fetch('/api/status').catch(() => 0)")     # private route, must never be stored
        cached = page.evaluate("""async () => {
          const out = []; for (const n of await caches.keys())
            for (const r of await (await caches.open(n)).keys()) out.push(new URL(r.url).pathname);
          return out.sort(); }""")
        assert cached == sorted(pwa_manifest.SHELL_ASSETS), cached
        manifest = page.evaluate("fetch('/manifest.webmanifest').then(r => r.json())")
        assert manifest["display"] == "standalone" and any(i["purpose"] == "maskable" for i in manifest["icons"])
        context.close()


def test_install_button_appears_on_beforeinstallprompt_and_prompts_once(room):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.page.evaluate("""() => { window.__prompted = 0;
          const e = new Event('beforeinstallprompt', {cancelable: true});
          e.prompt = () => { window.__prompted++; };
          e.userChoice = Promise.resolve({outcome: 'dismissed'});
          window.dispatchEvent(e); window.__defaultPrevented = e.defaultPrevented; }""")
        button = g.page.locator("#installAppButton")
        button.wait_for(state="visible", timeout=30000)
        assert button.inner_text() == "Install SmoothCast app"
        assert g.page.evaluate("window.__defaultPrevented") is True
        box = button.bounding_box()
        assert box["height"] >= 40 and box["x"] >= 0 and box["x"] + box["width"] <= 390 + 1
        button.click()
        g.page.wait_for_function("() => window.__prompted === 1", timeout=30000)
        button.click(force=True)                       # the saved event is spent: no second prompt
        g.page.wait_for_timeout(200)
        assert g.page.evaluate("window.__prompted") == 1
        g.assert_clean()


def test_no_install_row_when_the_browser_offers_nothing(room):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.page.wait_for_timeout(300)
        row = g.page.locator("#installApp")
        assert row.count() == 0 or not row.is_visible()
        g.assert_clean()


class _Daemon:
    """A loopback port in front of the room that can go away and come back, as a daemon restart does."""

    def __init__(self, target_port: int) -> None:
        import socket
        self._socket, self.target = socket, target_port
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        self.port = probe.getsockname()[1]
        probe.close()
        self.origin = f"http://127.0.0.1:{self.port}"
        self._open: list = []
        self.listener = None
        self.start()

    def start(self) -> None:
        import threading
        listener = self._socket.socket()
        listener.setsockopt(self._socket.SOL_SOCKET, self._socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(32)
        self.listener = listener
        threading.Thread(target=self._accept, args=(listener,), daemon=True).start()

    def _accept(self, listener) -> None:
        import threading
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            try:
                upstream = self._socket.create_connection(("127.0.0.1", self.target), timeout=5)
                upstream.settimeout(None)
            except OSError:
                client.close()
                continue
            self._open += [client, upstream]
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(src, dst) -> None:
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.close()
                except OSError:
                    pass

    def stop(self) -> None:
        try:
            self.listener.shutdown(self._socket.SHUT_RDWR)   # wakes the blocked accept() on Linux
        except OSError:
            pass
        self.listener.close()
        for s in self._open:
            try:
                s.shutdown(self._socket.SHUT_RDWR)
                s.close()
            except OSError:
                pass
        self._open.clear()


def test_app_window_shows_the_offline_page_while_the_daemon_is_down_and_returns_by_itself(room):
    """#3457: an app window reloaded during a daemon restart must not stay stuck on an error page."""
    daemon = _Daemon(room.port)
    room.server._allowed_hosts.add(f"127.0.0.1:{daemon.port}")   # the browser addresses the restartable port
    try:
        with chromium() as browser:
            context = browser.new_context(viewport={"width": 390, "height": 844})
            page = context.new_page()
            page.goto(daemon.origin + "/", wait_until="load")
            page.evaluate("navigator.serviceWorker.ready.then(r => r.scope)")
            page.reload(wait_until="load")                 # the worker controls the page from here on
            page.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=30000)
            room_title = page.title()

            daemon.stop()
            page.reload(wait_until="load")
            assert page.title() == "SmoothCast is not reachable"
            retry = page.locator("#offlineRetry")
            box = retry.bounding_box()
            assert box["height"] >= 44 and box["width"] >= 44
            page.wait_for_function("() => document.getElementById('offlineState').textContent.includes('Trying again')")
            retry.click()                                  # still down: it says so and keeps waiting
            page.wait_for_function("() => document.getElementById('offlineState').textContent.includes('Trying again')")
            assert page.url == daemon.origin + "/"

            daemon.start()
            page.wait_for_function(f"() => document.title === {room_title!r}", timeout=30000)
            assert page.url == daemon.origin + "/"
            context.close()
    finally:
        daemon.stop()
