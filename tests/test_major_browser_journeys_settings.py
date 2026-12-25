"""Acceptance journey for the host Settings panels in a real browser (#3148, #2094).

Each host panel (Shared room, appearance, Folders, Maintenance, Transfer, magnets,
room access, room lock, receivers) must be named and reachable by keyboard at 320 px
and at desktop width; a guest never sees the controls and gets 403 from every
host-only route; every write carries the session's CSRF token and is refused
without it; and a failed load or save is shown, never silent. Persistence across a
daemon restart is proved against the real daemon in
``tests/test_major_browser_journeys_settings_restart.py``.
"""
from __future__ import annotations

import pytest

import api_spec
import magnet_sources
import portal_host_maintenance
import portal_routing
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until
from test_major_browser_journeys_find import FixtureProvider

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

PANELS = ("@#roomNameForm",  # Shared room: the section holding the rename form
          "#hostSettingsControls", "#hostFolders", "#hostMaintenance", "#hostTransfer",
          "#magnetSettingsPanel", "#roomAccessPanel", "#roomLockPanel", "#hostReceiversPanel", "#tmdbPanel")

# Accessible name per WAI-ARIA order (labelledby, label, <label>, content, title);
# a placeholder alone is not a name.
_NAME_JS = """
const nameOf = el => {
  const by = el.getAttribute('aria-labelledby');
  if (by) { const t = by.split(/\\s+/).map(id => document.getElementById(id)?.textContent || '').join(' ').trim(); if (t) return t; }
  const aria = (el.getAttribute('aria-label') || '').trim(); if (aria) return aria;
  if (el.labels && el.labels.length) { const t = [...el.labels].map(l => l.textContent).join(' ').trim(); if (t) return t; }
  if (['BUTTON', 'SUMMARY', 'A'].includes(el.tagName)) { const t = (el.textContent || '').trim(); if (t) return t; }
  if (el.tagName === 'INPUT' && ['button', 'submit'].includes(el.type) && el.value.trim()) return el.value.trim();
  return (el.getAttribute('title') || '').trim();
};
"""

_INVENTORY = "(panels) => {" + _NAME_JS + """
  const out = {panels: {}, controls: [], unnamed: [], overflow: []};
  const vw = document.documentElement.clientWidth;
  let n = 0;
  for (const id of panels) {
    const panel = id.startsWith('@') ? document.querySelector(id.slice(1))?.closest('section') : document.querySelector(id);
    if (!panel || !panel.checkVisibility()) { out.panels[id] = null; continue; }
    const head = panel.querySelector('h2,h3,h4,legend,summary');
    out.panels[id] = nameOf(panel) || (head ? head.textContent.trim() : '');
    if (panel.scrollWidth > panel.clientWidth + 1) out.overflow.push(id + ' scrolls sideways');
    for (const el of panel.querySelectorAll('button,select,input,textarea,summary,a[href]')) {
      if (!el.checkVisibility() || el.disabled || el.tabIndex < 0) continue;
      if (el.type === 'radio' && !el.checked && panel.querySelector(`input[type=radio][name="${el.name}"]:checked`)) continue;
      const mark = 'p' + (n++);
      el.dataset.scProbe = mark;
      const label = nameOf(el);
      out.controls.push(mark);
      if (!label) out.unnamed.push(id + ': ' + el.outerHTML.slice(0, 120));
      const r = el.getBoundingClientRect();
      if (r.right > vw + 1 || r.left < -1) out.overflow.push(id + ': ' + (label || el.tagName) + ' clipped');
    }
  }
  return out;
}"""


def _join(browser, room, name, viewport, *, host):
    room.server.is_host_client = lambda client: host  # the role is fixed at login
    return Guest(browser, room, name, viewport)


def _settled_host(browser, room, viewport):
    host = _join(browser, room, "Host", viewport, host=True)
    host.open("advancedPanel")
    page = host.page
    page.wait_for_function("() => { const c = document.getElementById('hostSettingsControls');"
                           " return c && !c.hidden && !c.querySelector('[id^=hostSetting-]:disabled'); }")
    return host


def _select_group(page, anchor):
    """Navigate as an operator: desktop links or the narrow-screen selector."""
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


def _host_inventory(page, width):
    """Audit each subsection separately, including all host controls reached by Tab."""
    covered = set()
    links = page.locator("#settingsJump a[data-settings-jump]")
    # All host groups are known by the time their data has loaded. The
    # independent panels may still be fetching; wait for their host gates.
    for panel in PANELS:
        page.wait_for_function("sel => { const el = document.querySelector(sel);"
                               " return el && !el.closest('[hidden]'); }", arg=panel.lstrip("@"))
    for link in links.all():
        if link.evaluate("el => el.hidden"):
            continue
        _select_group(page, link.get_attribute("href")[1:])
        closed = page.locator("#hostMaintenance details:not([open]) > summary:visible")
        for _ in range(closed.count()):
            closed.first.focus()
            page.keyboard.press("Enter")
        page.evaluate("() => document.querySelectorAll('[data-sc-probe]').forEach(el => delete el.dataset.scProbe)")
        seen = page.evaluate(_INVENTORY, list(PANELS))
        visible = {pid: label for pid, label in seen["panels"].items() if label is not None}
        covered.update(visible)
        assert all(visible.values()), f"host panels without an accessible name: {visible}"
        assert not seen["unnamed"], f"controls without an accessible name: {seen['unnamed']}"
        assert not seen["overflow"], f"at {width} px: {seen['overflow']}"
        wanted = set(seen["controls"])
        page.locator("#roomSettingsHeading").evaluate("el => { el.tabIndex = -1; el.focus(); }")
        reached = set()
        for _ in range(len(wanted) * 3 + 200):
            if reached >= wanted:
                break
            page.keyboard.press("Tab")
            mark = page.evaluate("() => document.activeElement?.dataset?.scProbe || ''")
            if mark:
                reached.add(mark)
        missing = sorted(wanted - reached, key=lambda m: int(m[1:]))
        described = page.evaluate(
            "marks => marks.map(m => document.querySelector(`[data-sc-probe=${m}]`).outerHTML.slice(0, 120))",
            missing)
        assert not missing, f"not reachable by Tab at {width} px: {described}"
    assert covered == set(PANELS), f"host panels not shown to the host: {set(PANELS) - covered}"


@pytest.mark.parametrize("width", [320, 1280])
def test_host_settings_panels_are_named_and_every_control_is_reached_by_tab(width):
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page = host.page
            _host_inventory(page, width)
            host.assert_clean()
    finally:
        room.close()


# Deliberately open to any paired session: pure ordering of names the guest supplies (#3063).
GUEST_ACTIONS = {"music_order"}


def test_the_only_guest_maintenance_action_is_documented_as_such():
    doc = getattr(portal_host_maintenance, portal_host_maintenance.ACTIONS["music_order"]).__doc__
    assert "any paired session" in doc


def _host_routes():
    """Every host-only route in the API contract, plus every host maintenance action."""
    routes = []
    for (path, method), cap in api_spec.ROUTE_CAPABILITIES.items():
        if cap == "room:host" and "{" not in path:
            routes.append((method.upper(), path, {}))
    for action in portal_host_maintenance.ACTIONS:
        if action not in GUEST_ACTIONS:
            routes.append(("POST", "/api/update", {"action": action}))
    return routes


_FETCH = """async ([method, path, body, token]) => {
  const headers = {...clientHeaders};
  if (method !== 'GET') { headers['Content-Type'] = 'application/json'; if (token !== null) headers['X-CSRF-Token'] = token; }
  const r = await fetch(path, {method, credentials: 'same-origin', cache: 'no-store', headers,
                               body: method === 'GET' ? undefined : JSON.stringify(body)});
  let data = {}; try { data = await r.json(); } catch (_) {}
  return [r.status, data.error || '', data.code || ''];
}"""


def test_guest_never_sees_host_settings_and_every_host_route_refuses_them():
    room = Room([])
    # This case is about authority, not pacing: every host route plus four receiver ops is more than
    # the 12-token mutation burst, so a fast browser would see 429 where the contract says 403.
    room.server.request_limiter.retry_after = lambda *_args: 0.0
    try:
        with chromium() as browser:
            _settled_host(browser, room, (1280, 900))
            guest = _join(browser, room, "Ann", (1280, 900), host=False)
            guest.open("advancedPanel")
            page = guest.page
            page.wait_for_timeout(1500)  # give any late host-panel loader its chance to misfire
            for link in page.locator("#settingsJump a[data-settings-jump]").all():
                if link.evaluate("el => el.hidden"):
                    continue
                _select_group(page, link.get_attribute("href")[1:])
                seen = page.evaluate(_INVENTORY, list(PANELS[1:]))
                shown = {pid: label for pid, label in seen["panels"].items() if label is not None}
                assert not (set(shown) - {"#hostReceiversPanel"}), f"guest sees host panels: {shown}"
                assert not page.locator("#roomNameForm").is_visible(), "guest sees the room rename form"
            token = page.evaluate("() => csrf")
            assert token
            leaks = []
            for method, path, body in _host_routes():
                status, error, code = page.evaluate(_FETCH, [method, path, body, token])
                # Attributable: refused for want of host authority, not for a dead session.
                if status != 403 or not (code == "portal.missing_capability" or "host" in error.lower()):
                    leaks.append(f"{method} {path} {body} -> {status} {code} {error}")
            for op in ("add", "check", "check_film", "clear_activity"):
                status, error, code = page.evaluate(_FETCH, ["POST", "/api/receivers", {"op": op}, token])
                assert status == 403 and "host" in error.lower()
            assert not leaks, "host-only routes answered a guest:\n" + "\n".join(leaks)
            # Every refusal was the guest's (403); nothing else may have failed.
            assert all(e.endswith("-> 403") for e in guest.http_errors), guest.http_errors
    finally:
        room.close()


def test_every_settings_write_is_a_csrf_checked_route_and_the_page_always_sends_the_token():
    unchecked = [r.path for r in portal_routing.ROUTES
                 if r.method != "GET" and not r.csrf
                 # sendBeacon cannot set headers: the lease token in the body is the proof.
                 and r.path not in {"/api/login", "/api/launch-tab/release"}]
    assert not unchecked, f"state-changing routes without CSRF: {unchecked}"
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (1280, 900))
            page = host.page
            token = page.evaluate("() => csrf")
            writes = []
            page.on("request", lambda req: writes.append(req) if req.method != "GET" else None)
            box = page.locator("[id^=hostSetting-][type=checkbox]").first
            _show_control(page, box)
            box.check() if not box.is_checked() else box.uncheck()
            page.wait_for_function("() => /Saved on this computer/.test(document.getElementById('hostSettingsStatus').textContent)")
            # The journey host does not model a rename (the daemon journey proves it saves); the
            # request the page sends is what is checked here.
            _select_group(page, "settingsYou")
            page.locator("#roomNameInput").fill("Den")
            with page.expect_request(lambda req: req.url.endswith("/api/room/rename")):
                page.locator("#saveRoomName").click()
            sent = [(req.url, req.headers.get("x-csrf-token")) for req in writes]
            assert sent and all(value == token for _, value in sent), sent

            refused = []
            for method, path, body in _host_routes():
                if method == "GET":
                    continue
                for label, bad in (("missing", None), ("wrong", "0" * len(token))):
                    status, _error, _code = page.evaluate(_FETCH, [method, path, body, bad])
                    if status != 403:
                        refused.append(f"{label} token: {method} {path} {body} -> {status}")
            assert not refused, "writes accepted without the session's CSRF token:\n" + "\n".join(refused)
            # Positive control: the same request with the right token is not refused.
            status, error, _ = page.evaluate(_FETCH, ["POST", "/api/update", {"action": "threads"}, token])
            assert status == 200, error
    finally:
        room.close()


def _fail(page, path, method, status, message):
    def handle(route):
        if route.request.method != method:
            return route.fallback()
        route.fulfill(status=status, content_type="application/json",
                      body='{"ok":false,"error":"%s"}' % message)
    page.route(lambda url: url.split("?", 1)[0].endswith(path), handle)


def _fail_op(page, path, method, match, message):
    """Fail only the request whose JSON body carries *match* (one panel's op on a shared route)."""
    def handle(route):
        req = route.request
        if req.method != method:
            return route.fallback()
        if match:
            try:
                body = req.post_data_json or {}
            except ValueError:
                body = {}
            if any(body.get(key) != value for key, value in match.items()):
                return route.fallback()
        route.fulfill(status=500, content_type="application/json",
                      body='{"ok":false,"error":"%s"}' % message)
    page.route(lambda url: url.split("?", 1)[0].endswith(path), handle)


def _confirm(guest, *prefixes):
    # The guest's own dialog handler dismisses unexpected dialogs first; name the confirm to accept.
    guest.accept_confirms = prefixes


# One write per host panel, failed at its own route and op, must say so in that panel (#3587).
WRITE_FAILURES = {
    "folders": ("/api/update", {"action": "folders", "op": "screenshot_reset"},
                "() => { const b = document.getElementById('hostScreenshotFolderReset'); b.disabled = false; b.click(); }",
                "#hostFoldersStatus"),
    "maintenance": ("/api/update", {"action": "playback", "op": "screenshot"},
                    "() => document.getElementById('hostScreenshot').click()", "#hostHousekeepStatus"),
    "transfer": ("/api/export", None, "() => document.getElementById('hostExportRun').click()", "#hostExportFiles"),
    "room-access": ("/api/room/access", {"op": "sign_out_all"},
                    "() => document.getElementById('roomAccessSignOutAll').click()", "#roomAccessStatus"),
    "room-lock": ("/api/room/access", {"op": "lock"},
                  "() => document.getElementById('roomLockToggle').click()", "#roomLockStatus"),
    "receivers": ("/api/receivers", {"op": "add"},
                  "() => { document.getElementById('hostReceiverAddress').value = '192.168.1.40';"
                  " document.getElementById('hostReceiverAdd').click(); }", "#hostReceiverStatus"),
}


@pytest.mark.parametrize("panel", sorted(WRITE_FAILURES))
def test_every_host_panel_shows_its_failed_write(panel):
    path, match, trigger, status = WRITE_FAILURES[panel]
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (1280, 900))
            page = host.page
            _select_group(page, {"folders": "hostFolders", "maintenance": "hostMaintenance",
                                 "transfer": "hostMaintenance"}.get(panel, "roomAccessPanel"))
            if panel == "room-lock":  # the toggle is usable only once the lock state is known
                page.locator("#roomLockToggle:enabled").wait_for(timeout=8000)
            _confirm(host, "Sign everyone out?")
            _fail_op(page, path, "GET" if path == "/api/export" else "POST", match, "Injected failure (test)")
            page.evaluate(trigger)
            page.wait_for_function("sel => /Injected failure \\(test\\)/.test(document.querySelector(sel).textContent)",
                                   arg=status, timeout=8000)
    finally:
        room.close()


# Panels that load their own state: a failed load is shown, and nothing claims a state it never read.
LOAD_FAILURES = {
    "folders": ("/api/update", "POST", {"action": "folders", "op": "state"}, "#hostFoldersStatus"),
    "maintenance": ("/api/update", "GET", None, "#hostUpdateStatus"),
    "room-lock": ("/api/room/access", "POST", {"op": "status"}, "#roomLockStatus"),
}


@pytest.mark.parametrize("panel", sorted(LOAD_FAILURES))
def test_host_panels_that_cannot_load_say_so(panel):
    path, method, match, status = LOAD_FAILURES[panel]
    room = Room([])
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True
            context = browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
            page = context.new_page()
            _fail_op(page, path, method, match, "Unavailable here (test)")
            page.goto(room.origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Host")
            page.locator("#loginForm button").click()
            page.locator("#playbackHeading").wait_for(state="attached")
            page.locator('nav a[href="#advancedPanel"]').first.click()
            _select_group(page, {"folders": "hostFolders", "maintenance": "hostMaintenance",
                                 "room-lock": "roomAccessPanel"}[panel])
            page.wait_for_function("sel => /Unavailable here \\(test\\)/.test(document.querySelector(sel).textContent)",
                                   arg=status, timeout=8000)
            if panel == "room-lock":
                toggle = page.locator("#roomLockToggle")
                assert toggle.is_disabled(), "the lock toggle acts on a state it never read"
                assert "open to new guests" not in page.locator("#roomLockState").text_content()
                page.unroute_all()
                page.locator("#roomLockToggle:enabled").wait_for(timeout=30000)  # retried by itself
                page.wait_for_function("() => !/test/.test(document.getElementById('roomLockStatus').textContent)")
                assert "open to new guests" in page.locator("#roomLockState").text_content()
    finally:
        room.close()


def test_a_failed_settings_save_is_shown_and_the_control_stays_usable():
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (1280, 900))
            page = host.page
            _fail(page, "/api/settings", "POST", 500, "Settings disk is full (test)")
            box = page.locator("[id^=hostSetting-][type=checkbox]").first
            _show_control(page, box)
            box.check() if not box.is_checked() else box.uncheck()
            page.wait_for_function("() => /disk is full/.test(document.getElementById('hostSettingsStatus').textContent)")
            assert box.is_enabled()
    finally:
        room.close()


@pytest.mark.parametrize("path,status_id,save_id", [
    ("/api/settings", "hostSettingsStatus", None),
    ("/api/settings/magnets", "magnetSettingsStatus", "magnetSettingsSave"),
])
def test_host_settings_that_cannot_load_say_so_instead_of_vanishing(path, status_id, save_id):
    room = Room([])
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True
            context = browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
            page = context.new_page()
            _fail(page, path, "GET", 503, "Unavailable here (test)")
            page.goto(room.origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Host")
            page.locator("#loginForm button").click()
            page.locator("#playbackHeading").wait_for(state="attached")
            page.locator('nav a[href="#advancedPanel"]').first.click()
            status = page.locator(f"#{status_id}")
            _select_group(page, "settings-playback" if save_id is None else "magnetSettingsPanel")
            status.wait_for(state="visible", timeout=8000)
            page.wait_for_function("id => /Unavailable here \\(test\\)/.test(document.getElementById(id).textContent)",
                                   arg=status_id, timeout=8000)
            if save_id:  # nothing unloaded can be saved over the host's real choices
                assert page.locator(f"#{save_id}").is_disabled()
            page.unroute_all()
            page.wait_for_function("id => !/test/.test(document.getElementById(id).textContent)",
                                   arg=status_id, timeout=30000)  # retried by itself
    finally:
        room.close()


@pytest.mark.parametrize("pin_required", [False, True])
def test_restored_guest_on_owner_computer_can_reauthenticate_settings(pin_required):
    """A real local request with an old guest cookie must offer safe recovery."""
    room = Room([])
    try:
        with chromium() as browser:
            recognize = room.server.is_host_client
            guest = _join(browser, room, "Owner", (1280, 900), host=False)
            page = guest.page
            # The page's static markup is there before the join answers: wait for the cookie itself.
            wait_until(lambda: any(c["name"] == "sc_portal_session" for c in guest.context.cookies()),
                       what="the guest session cookie")
            old_cookie = next(c["value"] for c in guest.context.cookies()
                              if c["name"] == "sc_portal_session")
            assert not room.server.session_is_host(old_cookie)
            shared: list[str] = []
            page.on("request", lambda request: "/api/find/links" in request.url and shared.append(request.url))
            room.server.is_host_client = recognize
            room.server.pin_required = pin_required
            page.reload(wait_until="domcontentloaded")
            shared.clear()  # the page before the reload was a real guest and may have read them
            guest.open("advancedPanel")
            if pin_required:
                page.locator("#hostAccessRecovery").wait_for(state="visible")
                assert page.locator("#hostSettingsControls").is_hidden()
                assert page.locator("#hostAccessLogin").is_visible()
                page.locator("#hostAccessPin").fill("wrong")
                page.locator("#hostAccessSubmit").click()
                page.locator("#hostAccessStatus").filter(has_text="Incorrect PIN").wait_for()
                assert not room.server.session_is_host(old_cookie)
                assert page.locator("#hostSettingsControls").is_hidden()
                page.locator("#hostAccessPin").fill("1234")
                page.locator("#hostAccessSubmit").click()
            # Open-house recovery is automatic; PIN rooms still authenticate
            # explicitly, on the original origin.
            page.locator("#hostSettingsControls").wait_for(state="attached")
            page.wait_for_function(
                "() => !document.getElementById('hostSettingsControls').hidden")
            new_cookie = next(c["value"] for c in guest.context.cookies()
                              if c["name"] == "sc_portal_session")
            assert new_cookie != old_cookie and room.server.session_is_host(new_cookie)
            assert not room.server.session_is_host(old_cookie)
            assert page.locator("#hostAccessRecovery").is_hidden()
            assert page.url.startswith(room.origin + "/")
            assert room.app.now_playing is None
            assert not guest.errors and not guest.blocked
            assert all(e == "POST /api/login -> 401" for e in guest.http_errors), guest.http_errors
            # Open house signs the owner in at once, so no guest read may straddle that. A PIN room
            # renders this computer as a guest until the PIN is typed, and a guest may read the links.
            assert pin_required or shared == [], "the room's own computer must not use the guest read"
            guest.context.close()
    finally:
        room.close()


def test_remote_guest_gets_local_settings_guidance_not_a_host_login_form():
    room = Room([])
    try:
        with chromium() as browser:
            guest = _join(browser, room, "Guest", (390, 844), host=False)
            guest.open("advancedPanel")
            page = guest.page
            page.locator("#hostAccessRecovery").wait_for(state="visible")
            assert page.locator("#hostAccessLogin").is_hidden()
            assert page.locator("#hostAccessLocal").is_visible()
            assert page.locator("#hostAccessLocal").get_attribute("href") is None
            assert "not recognised as local" in page.locator("#hostAccessLocal").text_content()
            assert page.url.startswith(room.origin + "/")
            assert page.locator("#hostSettingsControls").is_hidden()
            guest.assert_clean()
    finally:
        room.close()


def test_local_owner_recovers_failed_queue_actions_on_original_origin(tmp_path):
    """Real guest-to-host cookie recovery must reach the Queue, not just Settings."""
    import json

    import link_acquisition as acquisition
    from test_link_acquisition_recovery import JOURNAL, Provider

    first, second = "a" * 24, "b" * 24
    (tmp_path / JOURNAL).write_text(json.dumps({"schema": acquisition.JOURNAL_SCHEMA, "jobs": [
        {"id": first, "kind": "youtube", "identity": "abcdefghijk", "stage": "failed"},
        {"id": second, "kind": "youtube", "identity": "bbbbbbbbbbb", "stage": "failed"},
    ]}), encoding="utf-8")
    room = Room([])
    jobs = acquisition.LinkJobs(tmp_path, Provider(), lambda *_: None, room.server.session_key_active)
    jobs._start_worker = lambda job: None
    room.server.link_jobs = jobs
    try:
        with chromium() as browser:
            recognize = room.server.is_host_client
            guest = _join(browser, room, "Owner", (1280, 900), host=False)
            guest.open("queuePanel")
            page = guest.page
            rows = page.locator('#queue .queue-item[data-stage="failed"]')
            rows.first.wait_for(state="visible")
            assert rows.count() == 2
            # Guest parity: these shared actions work before host recovery too.
            assert rows.first.get_by_text("Retry", exact=True).is_visible()
            assert rows.first.get_by_text("Remove", exact=True).is_visible()
            old = next(c["value"] for c in guest.context.cookies() if c["name"] == "sc_portal_session")
            room.server.is_host_client = recognize
            page.reload(wait_until="domcontentloaded")
            rows.first.get_by_text("Remove", exact=True).wait_for(state="visible")
            assert rows.first.get_by_text("Retry", exact=True).is_visible()
            assert page.url.startswith(room.origin + "/")
            assert not room.server.session_is_host(old)
            new = next(c["value"] for c in guest.context.cookies() if c["name"] == "sc_portal_session")
            assert new != old and room.server.session_is_host(new)
            rows.first.get_by_text("Remove", exact=True).click()
            page.wait_for_function("() => document.querySelectorAll('#queue .queue-item[data-stage=failed]').length === 1")
            rows.first.get_by_text("Retry", exact=True).click()
            page.wait_for_function("() => document.querySelectorAll('#queue .queue-item[data-stage=failed]').length === 0")
            assert not jobs.provider.calls
            assert any(row["stage"] == "pending" for row in jobs.snapshot())
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1280])
def test_search_links_and_trackers_render_full_and_ticks_persist(width, tmp_path, monkeypatch):
    """#9139: both lists are pre-filled, ticking survives a reload, and Find offers the ticked links."""
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)  # a fresh install each width
    room = Room([])
    # A synthetic provider: the real Magnet button, no catalogue or peer contacted.
    room.server.link_readiness_provider = FixtureProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page = host.page
            _select_group(page, "magnetSettingsPanel")
            links, trackers = page.locator("#magnetLinkRows li>label input"), page.locator("#magnetTrackerTicks input")
            page.wait_for_function("() => document.querySelectorAll('#magnetTrackerTicks input').length >= 20")
            assert links.count() == 8 and all(box.is_checked() for box in links.all())
            ticked = sum(box.is_checked() for box in trackers.all())
            assert ticked == 8  # the owner's enabled trackers stay ticked; new rows are not
            extra = page.locator("#magnetTrackerTicks input:not(:checked)").first
            url = extra.evaluate("el => el.closest('label').textContent")
            extra.check()
            links.first.uncheck()
            shared = page.locator("#magnetLinkRows .tracker-row-actions input")
            assert shared.count() == 8 and all(box.is_checked() for box in shared.all())
            page.locator("#magnetLinkRows button[aria-label^='Edit ']").nth(2).click()
            page.locator("#magnetLinkUrl").fill("https://private.example/s?passkey=abc123&q={query}")
            page.locator("#magnetLinkAdd").click()
            assert not shared.nth(2).is_checked(), "an edited address is hidden from guests"
            page.locator("#magnetLinkName").fill("Mine")
            page.locator("#magnetLinkUrl").fill("https://mine.example/?q={query}")
            page.locator("#magnetLinkAdd").click()
            assert not shared.nth(8).is_checked(), "an added address is hidden from guests"
            shared.nth(8).check()
            page.locator("#magnetSettingsSave").click()
            page.wait_for_function("() => document.getElementById('magnetSettingsStatus').textContent.startsWith('Saved')")
            assert page.evaluate("() => ['magnetLinkRows','magnetTrackerTicks'].every(id => {"
                                 " const el = document.getElementById(id); return el.scrollWidth <= el.clientWidth + 1; })")
            page.reload()
            page.wait_for_function("() => document.querySelectorAll('#magnetTrackerTicks input:checked').length === 9")
            assert links.count() == 9 and page.locator("#magnetLinkRows li>label input:checked").count() == 8
            assert not links.first.is_checked()
            assert [box.is_checked() for box in shared.all()] == [True, True, False] + [True] * 6
            assert url in page.evaluate("() => trackerDraft()")
            page.locator('nav a[href="#findPanel"]').first.click()
            page.locator("#findInput").fill("a b&c")
            page.locator("#magnetSearch").click()
            link = page.locator("#magnetSearchLinks a")
            link.first.wait_for(state="attached")
            page.locator("#magnetManualSearches > summary").click()
            link.first.wait_for(state="visible")
            assert link.count() == 8 and "Search Internet Archive" not in link.all_inner_texts()
            assert [link.first.get_attribute(k) for k in ("target", "rel")] == ["_blank", "noopener noreferrer"]
            assert link.first.get_attribute("href") == (
                "https://www.archive.org/search.php?query=a%20b%26c%20AND%20collection%3Afeature_films")
            host.assert_clean()
    finally:
        room.close()


def test_a_guest_gets_the_ticked_search_links_but_no_link_editor(tmp_path, monkeypatch):
    """#9139: guests may use the links; editing them stays with the host, as does a private address."""
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    store = magnet_sources.SearchLinks()
    store.save([*store.read(), {"name": "Private club", "on": True,
                                "url": "https://private.example/s?passkey=abc123&q={query}"}])
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            guest = _join(browser, room, "Guest", (320, 900), host=False)
            page = guest.page
            guest.open("findPanel")
            page.locator("#findInput").fill("a b&c")
            page.locator("#magnetSearch").click()
            link = page.locator("#magnetSearchLinks a")
            link.first.wait_for(state="attached")
            page.locator("#magnetManualSearches > summary").click()
            link.first.wait_for(state="visible")
            assert link.count() == 8 and link.first.inner_text() == "Search Internet Archive"
            served = page.evaluate("() => fetch('/api/find/links').then(r => r.text())")
            assert "abc123" not in served and "Private club" not in served and "Internet Archive" in served
            assert not page.locator("#magnetSettingsPanel").is_visible()
            assert page.evaluate("document.documentElement.scrollWidth") <= 320
            guest.assert_clean()
    finally:
        room.close()


def test_my_tracker_rows_hold_their_text_and_buttons_at_320px(tmp_path, monkeypatch):
    """#9139: the capped list must not squeeze rows until addresses and buttons collide."""
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (320, 900))
            page = host.page
            _select_group(page, "magnetSettingsPanel")
            page.wait_for_function("() => document.querySelectorAll('#magnetTrackerRows .tracker-row').length >= 8")
            spills = page.evaluate(
                "() => [...document.querySelectorAll('#magnetTrackerRows .tracker-row')].flatMap((row, i) => {"
                " const box = row.getBoundingClientRect();"
                " return [...row.querySelectorAll('.tracker-url, button')].filter(el => {"
                "  const r = el.getBoundingClientRect();"
                "  return r.top < box.top - 1 || r.bottom > box.bottom + 1;"
                " }).map(el => (i + 1) + ': ' + el.textContent); })")
            assert spills == []
            host.assert_clean()
    finally:
        room.close()


def test_list_search_rows_drive_find_one_title_at_a_time(tmp_path, monkeypatch):
    """#9139: the switches show in Settings, and a pasted list is searched through the real route."""
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    room, provider = Room([]), FixtureProvider()
    room.server.link_readiness_provider = provider
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (320, 900))
            page = host.page
            _select_group(page, "magnetSettingsPanel")
            boxes = page.locator("input[data-find-feature]")
            page.wait_for_function("() => [...document.querySelectorAll('input[data-find-feature]')].every(b => b.checked)")
            assert boxes.count() == 7
            page.locator('nav a[href="#findPanel"]').first.click()
            page.locator("#findLists > summary").click()
            page.locator("#findListText").fill("Nosferatu\nMetropolis")
            page.locator("#findListSearch").click()
            page.wait_for_function("() => document.getElementById('findListStatus').textContent === '2 of 2 titles searched.'",
                                   timeout=20000)
            assert provider.queries == ["Nosferatu", "Metropolis"]
            assert page.locator("#findListRows .queue-item").count() == 2
            assert page.evaluate("document.documentElement.scrollWidth") <= 320
            host.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1280])
def test_torrent_subscreen_is_separate_and_keeps_unsaved_draft(width):
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page = host.page
            _select_group(page, "roomAccessPanel")
            assert page.locator("#roomAccessPanel").is_visible()
            assert not page.locator("#magnetSettingsPanel").is_visible()
            assert not page.locator("#tmdbPanel").is_visible()
            _select_group(page, "magnetSettingsPanel")
            assert page.locator("#magnetSettingsPanel").is_visible()
            assert not page.locator("#roomAccessPanel").is_visible()
            assert not page.locator("#hostSettingsControls").is_visible()
            assert not page.locator("#tmdbPanel").is_visible()
            limit = page.locator("#magnetSettingLimit")
            limit.wait_for(state="visible")
            page.wait_for_function("() => !document.getElementById('magnetSettingsSave').disabled")
            previous = limit.input_value()
            draft = "13" if previous != "13" else "14"
            limit.fill(draft)
            _select_group(page, "tmdbPanel")
            assert page.locator("#tmdbPanel").is_visible()
            assert not page.locator("#magnetSettingsPanel").is_visible()
            _select_group(page, "magnetSettingsPanel")
            assert limit.input_value() == draft
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            limit.fill(previous)
            host.assert_clean()
    finally:
        room.close()
