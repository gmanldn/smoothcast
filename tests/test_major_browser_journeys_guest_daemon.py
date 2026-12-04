"""A real browser guest from a non-host address against the served daemon (#3554, #2094, #3552).

The daemon decides who is host by client address alone (``portal.is_host_client``: the
peer IP must equal the single bound IP). In a loopback harness every browser connects
from 127.0.0.1, so a "guest" browser would be the host too. Chromium cannot pick its
source address, so the guest browser goes through a test-only SOCKS5 relay that dials
the daemon from 127.0.0.2. The URL, Host and Origin stay ``127.0.0.1:<port>``, exactly
what the host check and the Host/Origin allow-list see for a real LAN guest.

The guest must not see the host-only People access panel or Settings controls, and the
daemon must answer its own in-page requests to those routes with 403 (with its own valid
CSRF token, while its ordinary status read is 200), so the refusal is the host check and
not a dead session. ``sc.py --core`` runs in a sandbox (isolated HOME/XDG, ``gi`` blocked),
loopback only, non-default port. Opt-in: ``SMOOTHCAST_BROWSER_SMOKE=1``.
"""
from __future__ import annotations

import socket
import struct
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import headless_e2e as e2e  # noqa: E402
from daemon_isolation import guarded  # noqa: E402
from browser_journeys import OPT_IN, SKIP_REASON  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

GUEST_SOURCE = "127.0.0.2"
HOST_WORDS = ("host", "computer running")


class SourceRelay:
    """Minimal SOCKS5 CONNECT relay: dials only *target*, always from *source*."""

    def __init__(self, target: tuple[str, int], source: str) -> None:
        self.target, self.source = target, source
        self.connections = 0
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._closed = threading.Event()
        threading.Thread(target=self._serve, name="guest-socks-relay", daemon=True).start()

    def close(self) -> None:
        self._closed.set()
        self._listener.close()

    def _serve(self) -> None:
        while not self._closed.is_set():
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    @staticmethod
    def _read(sock: socket.socket, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError("relay client closed")
            data += chunk
        return data

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            _ver, methods = self._read(client, 2)
            self._read(client, methods)
            client.sendall(b"\x05\x00")  # no authentication
            _ver, cmd, _rsv, atyp = self._read(client, 4)
            if atyp == 1:
                host = socket.inet_ntoa(self._read(client, 4))
            elif atyp == 3:
                host = self._read(client, self._read(client, 1)[0]).decode("ascii")
            else:
                raise ConnectionError("unsupported address type")
            (port,) = struct.unpack("!H", self._read(client, 2))
            if cmd != 1 or (host, port) != self.target:  # the room only, never anything else
                client.sendall(b"\x05\x02\x00\x01" + bytes(6))
                return
            upstream = socket.create_connection(self.target, timeout=30, source_address=(self.source, 0))
            upstream.settimeout(None)
            self.connections += 1
            client.sendall(b"\x05\x00\x00\x01" + bytes(6))
            threading.Thread(target=self._pipe, args=(upstream, client), daemon=True).start()
            self._pipe(client, upstream)
        except (OSError, ConnectionError, ValueError):
            pass
        finally:
            client.close()
            if upstream is not None:
                upstream.close()

    @staticmethod
    def _pipe(src: socket.socket, dst: socket.socket) -> None:
        try:
            while chunk := src.recv(65536):
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            for sock in (src, dst):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


def _join(page, origin: str, name: str) -> None:
    page.goto(origin + "/", wait_until="domcontentloaded")
    page.locator("#pin").fill(e2e.PIN)
    page.locator("#name").fill(name)
    page.locator("#loginForm button").click()
    page.locator("#playbackHeading").wait_for(state="attached", timeout=20000)


def _session(page) -> dict:
    return page.evaluate("async () => (await fetch('/api/session', {credentials: 'same-origin'})).json()")


_PROBE = """async ([method, path, body]) => {
  const s = await (await fetch('/api/session', {credentials: 'same-origin'})).json();
  // The same headers the page's own post() sends, so only the host check can refuse it.
  const init = {method, credentials: 'same-origin', headers: {
    'X-CSRF-Token': s.csrf, 'X-SmoothCast-Client-Build': s.build,
    'X-SmoothCast-Client-Schema': String(s.client_schema)}};
  if (body !== null) { init.body = JSON.stringify(body); init.headers['Content-Type'] = 'application/json'; }
  const r = await fetch(path, init);
  let error = '';
  try { error = (await r.json()).error || ''; } catch (_) {}
  return [r.status, error];
}"""


def _watch(page, who: str, origin: str, allowed: set[str], problems: list[str]) -> None:
    page.on("pageerror", lambda exc: problems.append(f"{who} page error: {exc}"))

    def response(reply):
        line = f"{reply.request.method} {reply.url[len(origin):].split('?')[0]} -> {reply.status}"
        if reply.status >= 400 and line not in allowed:
            problems.append(f"{who} {line}")
    page.on("response", response)
    page.route(lambda url: not url.startswith(origin + "/"), lambda route: route.abort())


def test_browser_guest_from_another_address_sees_no_host_controls_and_gets_403():
    from playwright.sync_api import sync_playwright

    sandbox = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    proc = sandbox.start_service(receiver.port)
    relay = None
    try:
        assert e2e.wait_for_socket(sandbox, proc, timeout=60), "daemon did not come up"
        origin = f"http://127.0.0.1:{sandbox.portal_port}"
        relay = SourceRelay(("127.0.0.1", sandbox.portal_port), GUEST_SOURCE)
        probes = (("GET", "/api/settings", None),
                  ("POST", "/api/settings", {"key": "density", "value": "compact"}),
                  ("POST", "/api/room/rename", {"name": "Taken"}),
                  ("POST", "/api/update", {"action": "folders", "op": "state"}),
                  ("POST", "/api/room/access", {"op": "lock"}),
                  ("POST", "/api/room/access", {"op": "sign_out_all", "confirmed": True}))
        base = {"GET /api/session -> 401", "GET /api/mesh -> 503"}
        refused = {f"{m} {p} -> 403" for m, p, _ in probes}
        problems: list[str] = []
        with sync_playwright() as pw:
            direct = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            # "<-loopback>" removes Chromium's implicit loopback bypass, so 127.0.0.1 goes via the relay.
            proxied = pw.chromium.launch(
                headless=True, args=["--disable-background-networking"],
                proxy={"server": f"socks5://127.0.0.1:{relay.port}", "bypass": "<-loopback>"})
            try:
                host = direct.new_context(service_workers="block").new_page()
                _watch(host, "host", origin, base, problems)
                _join(host, origin, "Host")
                guest = proxied.new_context(service_workers="block").new_page()
                _watch(guest, "guest", origin, base | refused, problems)
                _join(guest, origin, "Ann")

                # Identity first: the relay really carried the guest, and the daemon ranks it a guest.
                assert relay.connections > 0, "the guest browser bypassed the 127.0.0.2 relay"
                assert _session(host)["room"]["can_rename"] is True
                assert _session(guest)["room"]["can_rename"] is False

                # Host sees the People access panel listing the guest (the control the guest must lack).
                host.locator('nav a[href="#peoplePanel"]').first.click()
                host.locator("#peopleAccessPanel").wait_for(state="visible", timeout=20000)
                host.get_by_role("button", name="Remove guest Ann").wait_for(timeout=20000)

                # Guest: People shows the room but no access controls; Settings has no host controls.
                guest.locator('nav a[href="#peoplePanel"]').first.click()
                guest.locator("#people").wait_for(state="visible", timeout=20000)
                guest.wait_for_function(
                    "() => document.getElementById('people').textContent.includes('Host')", timeout=20000)
                guest.locator('nav a[href="#advancedPanel"]').first.click()
                guest.wait_for_timeout(2500)  # past the panels' 2 s re-render tick
                for panel in ("peopleAccessPanel", "roomAccessPanel", "hostSettingsControls"):
                    assert guest.locator(f"#{panel}").is_hidden(), f"guest can see #{panel}"
                visible = [b for b in guest.get_by_role("button", name="Sign everyone out").all() if b.is_visible()]
                assert not visible, "guest can see Sign everyone out"

                # Daemon: the guest's own authenticated requests are refused as not-host (sign-out last).
                answers = {f"{m} {p}": guest.evaluate(_PROBE, [m, p, b]) for m, p, b in probes}
                wrong = {k: v for k, v in answers.items()
                         if v[0] != 403 or not any(w in v[1].lower() for w in HOST_WORDS)}
                assert not wrong, f"the daemon answered a browser guest: {wrong}"
                assert guest.evaluate(_PROBE, ["GET", "/api/status", None])[0] == 200
                # The guest's refused sign-out signed nobody out: the host is still in.
                assert _session(host)["room"]["can_rename"] is True
                assert not problems, problems
            finally:
                proxied.close()
                direct.close()
    finally:
        if relay is not None:
            relay.close()
        e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()
