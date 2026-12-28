import urllib.request

import pytest

import donate
from test_portal import PortalRig


@pytest.mark.parametrize("url", [
    "https://buy.stripe.com/test_abc123",
    "https://donate.stripe.com/abc",
])
def test_accepts_stripe_links(url):
    assert donate.donation_url(url) == url


@pytest.mark.parametrize("url", [
    "", "   ", "http://buy.stripe.com/x", "https://evil.example/x",
    "https://buy.stripe.com.evil.example/x", "https://user@buy.stripe.com/x",
    "https://buy.stripe.com:8443/x", "javascript:alert(1)", "https://[bad",
])
def test_rejects_unsafe_links(url):
    assert donate.donation_url(url) is None


def test_env_override(monkeypatch):
    monkeypatch.setenv(donate.ENV_VAR, "https://buy.stripe.com/env")
    assert donate.donation_url() == "https://buy.stripe.com/env"
    monkeypatch.delenv(donate.ENV_VAR)
    assert donate.donation_url() is None


@pytest.fixture()
def room():
    rig = PortalRig()
    rig.server.pin_required = False
    yield rig
    rig.server.shutdown()
    rig.server.server_close()


def _get(rig, path):
    with urllib.request.urlopen(f"http://{rig.host}{path}", timeout=10) as response:
        return response.status, response.headers, response.read().decode()


def test_donate_page_is_public_self_contained_and_locked_down(room):
    status, headers, body = _get(room, "/donate")
    assert status == 200
    assert headers.get_all("Content-Security-Policy") == [donate.PAGE_CSP]
    assert headers["X-Content-Type-Options"] == "nosniff" and headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert not any(token in body for token in ("http://", "https://", "<script", "<form"))
    assert "<title>Donate · SmoothCast</title>" in body and body.count("<h1") == 1
    assert '<a class="home-btn" href="/">Home</a>' in body


def test_donate_control_leads_the_right_hand_masthead_group(room):
    body = _get(room, "/")[2]
    header = body[body.index('id="appBar"'):body.index("</header>")]
    assert header.index('id="donateButton"') < header.index('id="projectHeaderControl"')


def test_donate_control_fits_the_masthead_and_opens_a_new_tab(room):
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"Chromium is not installed: {exc}")
        context = browser.new_context(service_workers="block")
        page = context.new_page()
        page.goto(f"http://{room.host}/", wait_until="domcontentloaded")
        page.locator("#name").fill("Owner")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        for width in (320, 375, 768, 1280):
            page.set_viewport_size({"width": width, "height": 700})
            clashes = page.evaluate("""() => {
              const d = document.getElementById('donateButton').getBoundingClientRect();
              const bar = document.getElementById('appBar').getBoundingClientRect();
              const out = d.width < 44 || d.height < 44 || d.left < 0 || d.right > innerWidth || d.bottom > bar.bottom;
              return [...document.getElementById('appBar').children].filter(e => e.id !== 'donateButton'
                  && (e.matches('a,button,div') && !e.classList.contains('sc-cityscape'))).filter(e => {
                const r = e.getBoundingClientRect();
                return r.width && d.left < r.right - .5 && r.left < d.right - .5 && d.top < r.bottom - .5 && r.top < d.bottom - .5;
              }).map(e => e.id || e.className).concat(out ? ['outside'] : []); }""")
            assert clashes == [], (width, clashes)
        page.evaluate("window.donateMarker = 1")
        with context.expect_page() as opened:
            page.get_by_role("link", name="Donate").click()
        holding = opened.value
        holding.wait_for_load_state()
        assert holding.url.endswith("/donate")
        holding.get_by_role("link", name="Home").click()
        holding.wait_for_load_state()
        assert holding.url.rstrip("/") == f"http://{room.host}"
        assert page.evaluate("window.donateMarker") == 1
        browser.close()
