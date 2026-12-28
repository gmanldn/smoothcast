"""Browser focus continuity across notification dismissal; no live room or devices."""
import shutil

import pytest

import portal_toasts as t


@pytest.fixture(scope="module")
def browser():
    pw_api = pytest.importorskip("playwright.sync_api")
    with pw_api.sync_playwright() as pw:
        try:
            instance = pw.chromium.launch(headless=True, executable_path=shutil.which("chromium"))
        except pw_api.Error as exc:
            pytest.skip(f"headless Chromium unavailable: {exc}")
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    page.set_content('<button id="origin">Origin</button><button id="other">Other</button>'
                     '<span id="state"></span>' + t.panel_html())
    yield page
    context.close()


def show(page, kind):
    page.evaluate("label=>{document.querySelector('#state').textContent=label}", t._labels()["playing"])
    page.evaluate("label=>{document.querySelector('#state').textContent=label}", t._labels()[kind])


def test_dismiss_last_returns_to_previous_control(page):
    show(page, "error")
    page.locator("#origin").focus()
    page.locator(".toast button").focus()
    page.keyboard.press("Enter")
    assert page.locator(".toast").count() == 0
    assert page.evaluate("document.activeElement.id") == "origin"


def test_dismiss_moves_to_remaining_notification_then_returns(page):
    show(page, "error")
    show(page, "offline")
    page.locator("#origin").focus()
    page.locator(".toast button").first.focus()
    page.keyboard.press("Enter")
    assert page.locator(".toast").count() == 1
    assert page.locator(".toast button").evaluate("el=>el===document.activeElement")
    page.keyboard.press("Enter")
    assert page.locator(".toast").count() == 0
    assert page.evaluate("document.activeElement.id") == "origin"


def test_unfocused_removal_never_steals_focus(page):
    show(page, "error")
    page.locator("#origin").focus()
    page.locator(".toast button").focus()
    page.locator("#other").focus()
    page.locator(".toast button").evaluate("el=>el.click()")
    assert page.locator(".toast").count() == 0
    assert page.evaluate("document.activeElement.id") == "other"


@pytest.mark.parametrize("retire", ["el.remove()", "el.hidden=true", "el.disabled=true"])
def test_retired_origin_is_not_refocused(page, retire):
    show(page, "error")
    page.locator("#origin").focus()
    page.locator(".toast button").focus()
    page.locator("#origin").evaluate("el=>{" + retire + "}")
    page.keyboard.press("Enter")
    assert page.locator(".toast").count() == 0
    assert page.evaluate("document.activeElement===document.body")
