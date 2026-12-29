"""Host Settings against the real daemon: saved in a real browser, kept across a restart (#3148).

``sc.py --core`` runs in a sandbox (isolated HOME/XDG, ``gi`` blocked). The host
changes an appearance setting, the room name, a magnet setting and a library folder
through the page, the daemon is stopped with SIGTERM and started again, and a fresh
page must show every value. A guest (a second loopback address, so not the bound
host address) is refused by the daemon's own host check on the routes the in-process
journey room does not model.
"""
from __future__ import annotations

import http.client
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import headless_e2e as e2e  # noqa: E402
from daemon_isolation import guarded  # noqa: E402
from browser_journeys import OPT_IN, SKIP_REASON, chromium  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


class _GuestClient(e2e.PortalClient):
    """The same portal client, connecting from 127.0.0.2: never the host's bound address."""

    def request(self, method, path, body=None, *, headers=None):
        head = {"Host": f"{self.host}:{self.port}", "Origin": f"http://{self.host}:{self.port}",
                **(headers or {})}
        if self.cookie:
            head["Cookie"] = self.cookie
        if self.csrf:
            head["X-CSRF-Token"] = self.csrf
        if isinstance(body, dict):
            head["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=30,
                                          source_address=("127.0.0.2", 0))
        try:
            conn.request(method, path, body=body, headers=head)
            reply = conn.getresponse()
            raw = reply.read()
            hdrs = dict(reply.getheaders())
        finally:
            conn.close()
        data = json.loads(raw) if raw else {}
        return reply.status, data, hdrs


def _start(sandbox, receiver):
    proc = sandbox.start_service(receiver.port)
    ready = e2e.wait_for_socket(sandbox, proc, timeout=60)
    assert ready, "daemon did not come up:\n" + e2e.stop_process(proc)[-2000:]
    return proc


def _host_page(browser, origin):
    context = browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
    page = context.new_page()
    page.goto(origin + "/", wait_until="domcontentloaded")
    page.locator("#pin").fill(e2e.PIN)
    page.locator("#name").fill("Host")
    page.locator("#loginForm button").click()
    page.locator("#playbackHeading").wait_for(state="attached")
    page.locator('nav a[href="#advancedPanel"]').first.click()
    page.wait_for_function("() => { const c = document.getElementById('hostSettingsControls');"
                           " return c && !c.hidden && !c.querySelector('[id^=hostSetting-]:disabled'); }",
                           timeout=20000)
    return context, page




def _select_group(page, anchor):
    """Use the same Settings controls as the operator, not forced clicks."""
    link = page.locator(f'#settingsJump a[href="#{anchor}"]')
    link.wait_for(state="attached")
    page.wait_for_function("anchor => !Array.from(document.querySelectorAll('#settingsJump a')).find(a => a.hash === '#' + anchor).hidden",
                           arg=anchor, timeout=20000)
    picker = page.locator("#settingsGroupSelect")
    if picker.is_visible():
        picker.select_option(anchor)
    else:
        link.click()


def _show_control(page, control):
    group = control.evaluate("el => el.closest('[data-settings-group]').dataset.settingsGroup.split(' ')[0]")
    anchor = page.locator("#settingsJump a[data-settings-jump]").nth(int(group)).get_attribute("href")[1:]
    _select_group(page, anchor)
    control.wait_for(state="visible", timeout=20000)


def test_host_settings_saved_in_the_page_survive_a_daemon_restart_and_guests_are_refused():
    sandbox = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    shelf = sandbox.home / "Films"
    shelf.mkdir()
    origin = f"http://127.0.0.1:{sandbox.portal_port}"
    proc = _start(sandbox, receiver)
    try:
        guest = _GuestClient(sandbox.portal_port)
        guest.login("Ann")
        refused = {}
        for method, path, body in (("GET", "/api/settings", None),
                                   ("POST", "/api/settings", {"key": "density", "value": "compact"}),
                                   ("POST", "/api/room/rename", {"name": "Taken"}),
                                   ("POST", "/api/update", {"action": "folders", "op": "state"})):
            status, data, _ = guest.request(method, path, body)
            refused[f"{method} {path}"] = (status, data.get("error", ""))
        # Attributable: a host refusal, not a dead session (the guest's own status read works).
        assert guest.request("GET", "/api/status")[0] == 200
        wrong = {k: v for k, v in refused.items() if v[0] != 403 or "host" not in v[1].lower()}
        assert not wrong, f"the daemon answered a guest: {wrong}"

        with chromium() as browser:
            context, page = _host_page(browser, origin)
            box = page.locator("[id^=hostSetting-][type=checkbox]").first
            _show_control(page, box)
            key = box.get_attribute("id")
            want = not box.is_checked()
            box.set_checked(want)
            page.wait_for_function("() => /Saved on this computer/.test(document.getElementById('hostSettingsStatus').textContent)")

            _select_group(page, "settingsYou")
            page.locator("#roomNameInput").fill("Den")
            page.locator("#saveRoomName").click()
            page.wait_for_function("() => !/Saving/.test(document.getElementById('roomNameStatus').textContent)")
            assert "updated" in page.locator("#roomNameStatus").text_content(), page.locator("#roomNameStatus").text_content()
            page.wait_for_function("() => document.getElementById('homeHeading').textContent === 'Den'")

            assert not page.locator("#roomLockPanel").is_visible()
            _select_group(page, "roomAccessPanel")
            page.locator("#roomLockPanel").wait_for(state="visible")
            _select_group(page, "magnetSettingsPanel")
            limit = page.locator("#magnetSettingLimit")
            new_limit = "3" if limit.input_value() != "3" else "5"
            limit.fill(new_limit)
            assert page.locator("#magnetSettingOpenFilms").is_checked(), "the reviewed open films start on"
            page.locator("#magnetSettingOpenFilms").set_checked(False)
            page.locator("#magnetSettingsSave").click()
            page.wait_for_function("() => /^Saved/.test(document.getElementById('magnetSettingsStatus').textContent)")

            added = page.evaluate("""async path => { const d = await post('/api/update', {action: 'folders', op: 'library_add', path});
                                     return JSON.stringify(d); }""", str(shelf))
            assert str(shelf) in added, added
            context.close()

            e2e.stop_process(proc, timeout=15)
            assert proc.returncode is not None
            # sc.py exits before the daemon it spawned; the daemon must finish its own shutdown.
            deadline = time.monotonic() + 30
            while e2e._portal_answers(sandbox.portal_port) and time.monotonic() < deadline:
                time.sleep(0.1)
            assert not e2e._portal_answers(sandbox.portal_port), "daemon still serving after SIGTERM"
            proc = _start(sandbox, receiver)

            context, page = _host_page(browser, origin)
            _show_control(page, page.locator(f"#{key}"))
            assert page.locator(f"#{key}").is_checked() is want, f"{key} reverted after restart"
            assert page.locator("#homeHeading").text_content() == "Den", "room name reverted"
            _select_group(page, "magnetSettingsPanel")
            page.locator("#magnetSettingLimit").wait_for(state="visible")
            assert page.locator("#magnetSettingLimit").input_value() == new_limit, "magnet limit reverted"
            assert not page.locator("#magnetSettingOpenFilms").is_checked(), "the open-film switch turned itself back on"
            state = page.evaluate("async () => JSON.stringify(await post('/api/update', {action: 'folders', op: 'state'}))")
            assert str(shelf) in state, f"library folder lost after restart: {state}"
            context.close()
    finally:
        e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()


def _restart(sandbox, receiver, proc):
    e2e.stop_process(proc, timeout=15)
    deadline = time.monotonic() + 30
    while e2e._portal_answers(sandbox.portal_port) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not e2e._portal_answers(sandbox.portal_port), "daemon still serving after SIGTERM"
    return _start(sandbox, receiver)


def _refused_login(client, name):
    try:
        client.login(name)
    except AssertionError as exc:  # the harness asserts a 200 login and quotes the reply
        return str(exc)
    return ""


def test_room_lock_and_removed_guests_stay_in_force_across_a_daemon_restart():
    """Room lock and Room access (#3587): set in the page, still in force after SIGTERM and restart."""
    sandbox = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    origin = f"http://127.0.0.1:{sandbox.portal_port}"
    proc = _start(sandbox, receiver)
    try:
        ann = _GuestClient(sandbox.portal_port)
        ann.login("Ann")
        with chromium() as browser:
            context, page = _host_page(browser, origin)
            page.on("dialog", lambda dialog: dialog.accept())
            _select_group(page, "roomAccessPanel")
            page.locator("#roomLockToggle[aria-pressed='false']:enabled").wait_for(timeout=20000)
            page.locator("#roomLockToggle").click()
            page.locator("#roomLockToggle[aria-pressed='true']").wait_for(timeout=8000)
            page.locator("#roomAccessList").get_by_role("button", name="Remove guest Ann").click()
            page.locator("#roomAccessStatus").filter(has_text="was removed").wait_for(timeout=8000)
            context.close()
            assert ann.request("GET", "/api/status")[0] == 401, "a removed guest kept their session"
            assert "room.locked" in _refused_login(_GuestClient(sandbox.portal_port), "Bob")

            proc = _restart(sandbox, receiver, proc)

            context, page = _host_page(browser, origin)
            _select_group(page, "roomAccessPanel")
            page.locator("#roomLockToggle[aria-pressed='true']:enabled").wait_for(timeout=20000)
            assert "locked" in page.locator("#roomLockState").text_content()
            context.close()
            assert ann.request("GET", "/api/status")[0] == 401, "a removed guest is back after restart"
            assert "room.locked" in _refused_login(_GuestClient(sandbox.portal_port), "Cy"), \
                "the room lock was lost across the restart"
    finally:
        e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()


def test_sign_everyone_out_stays_in_force_across_a_daemon_restart():
    """Sign everyone out (#3587): every old session stays signed out after a restart.

    The sandbox pins the House PIN through SMOOTHCAST_PIN, so a restart deliberately
    restores that PIN; only sessions are checked here. Without the variable every
    start draws a new PIN.
    """
    sandbox = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    origin = f"http://127.0.0.1:{sandbox.portal_port}"
    proc = _start(sandbox, receiver)
    try:
        ann = _GuestClient(sandbox.portal_port)
        ann.login("Ann")
        with chromium() as browser:
            context, page = _host_page(browser, origin)
            page.on("dialog", lambda dialog: dialog.accept())
            _select_group(page, "roomAccessPanel")
            # Preserve the original host cookie independently of browser reload
            # or expiry; otherwise a missing cookie could masquerade as revocation.
            host = e2e.PortalClient(sandbox.portal_port)
            host.cookie = "; ".join(f"{c['name']}={c['value']}" for c in context.cookies(origin))
            assert host.cookie and host.request("GET", "/api/status")[0] == 200
            assert ann.request("GET", "/api/status")[0] == 200
            # The host panel may disappear immediately when its session is
            # revoked. The durable receipt and login transition are the contract,
            # not the lifetime of a transient success message in that panel.
            # The lock panel concurrently POSTs {op: "status"} to this same
            # route. Match the actual confirmed sign-out, not its background
            # status response (which contains "locked" instead of "signed_out").
            with page.expect_event("requestfinished", predicate=lambda req: (
                    req.method == "POST" and req.url == origin + "/api/room/access"
                    and req.post_data_json == {"op": "sign_out_all", "confirmed": True}),
                    timeout=8000) as finished:
                page.locator("#roomAccessSignOutAll").click()
            reply = finished.value.response()
            assert reply is not None and reply.status == 200
            assert reply.json() == {"ok": True, "signed_out": True}
            page.locator("#login").wait_for(state="visible", timeout=8000)
            page.locator("#dashboard").wait_for(state="hidden", timeout=8000)
            context.close()
        for name, client in (("host", host), ("guest", ann)):
            assert client.request("GET", "/api/status")[0] == 401, f"{name} session was not revoked"
        assert "Incorrect PIN" in _refused_login(_GuestClient(sandbox.portal_port), "Bob"), \
            "the old House PIN still works after Sign everyone out"
        proc = _restart(sandbox, receiver, proc)
        for name, client in (("host", host), ("guest", ann)):
            assert client.request("GET", "/api/status")[0] == 401, f"{name} session returned after restart"
    finally:
        e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()
