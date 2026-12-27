"""#9823: the room page says whether the TV is muted, from the real portal's status.

Fake DLNA renderer behind the real owner, host and web portal; the page is the served one.
"""
from __future__ import annotations

import pytest

from test_headless_e2e_dlna import e2e, receiver_ports, service, until  # noqa: F401

pytestmark = pytest.mark.integration

sync_api = pytest.importorskip("playwright.sync_api")


def test_host_and_guest_see_the_receivers_mute_state(service):  # noqa: F811
    owner, tv, client, _clip, publish = service
    renderer = tv.renderer()
    owner.attach(receiver_ports.make_receiver_port(renderer.key, dlna_by_key={renderer.key: renderer}))
    client.login()
    guest = e2e.PortalClient(client.port)
    guest.login("Guest")
    publish()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            pages = []
            for who in (client, guest):
                context = browser.new_context()
                name, value = who.cookie.split("=", 1)
                context.add_cookies([{"name": name, "value": value,
                                      "url": f"http://127.0.0.1:{who.port}"}])
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{who.port}/")
                pages.append(page)
            for muted, label in ((True, "Muted"), (False, "Mute")):
                client.action("mute")
                assert tv.muted is muted and guest.state()["muted"] is muted
                for page in pages:
                    for pane, button in (("playback", "#toggleMute"), ("audioPanel", "#audioMute")):
                        page.evaluate("pane => { location.hash = pane }", pane)
                        sync_api.expect(page.locator(button)).to_have_attribute(
                            "aria-pressed", str(muted).lower(), timeout=15000)
                        sync_api.expect(page.locator(button)).to_have_text(label)
        finally:
            browser.close()
