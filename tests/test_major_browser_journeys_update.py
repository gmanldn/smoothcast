"""Header update control in a real headless browser (#3987): orange glow when an update is ready,
a disabled in-progress label while it installs, and calm (no alarm strip) during its restart.
Production room page over a fake update runner; nothing is installed and no receiver is touched.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

STYLE = """() => { const b = document.getElementById('updateBtn'), s = getComputedStyle(b);
  return {text: b.textContent.trim(), disabled: b.disabled, ready: b.dataset.updateReady || '',
          anim: s.animationName, shadow: s.boxShadow, hidden: b.hidden,
          warn: getComputedStyle(document.documentElement).getPropertyValue('--warn').trim()}; }"""


class Runner:
    """The update runner contract (``snapshot``) with a settable state; ``apply`` must never run."""

    def __init__(self, snap: dict) -> None:
        self.snap = snap
        self.calls: list[str] = []

    def snapshot(self) -> dict:
        return dict(self.snap)

    def apply(self, confirmed: bool = False) -> dict:
        self.calls.append("apply")
        return {"ok": False, "message": "not from a render"}

    def check(self) -> None:
        self.calls.append("check")


READY = {"state": "available", "can_update": True, "restart_scope": "core", "candidate_label": "9.9.9",
         "target_version": "9.9.9", "message": "Ready."}


def _room(monkeypatch, snap):
    import config_persistence
    monkeypatch.setattr(config_persistence, "load_config", lambda: {})  # never the real profile
    room = Room([])
    room.server.update_runner = runner = Runner(snap)
    room.server.is_host_client = lambda client: True
    return room, runner


def test_ready_update_glows_orange_then_goes_quiet_and_never_installs_by_itself(monkeypatch):
    room, runner = _room(monkeypatch, dict(READY))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            btn = ann.page.locator("#updateBtn")
            btn.filter(has_text="Update and restart page").wait_for(timeout=15000)
            ready = ann.page.evaluate(STYLE)
            assert ready["ready"] == "ready" and not ready["disabled"], ready
            assert ready["anim"] == "scUpdateGlow", f"the ready glow must animate: {ready}"
            assert ready["shadow"] != "none", ready
            assert ann.page.evaluate("() => getComputedStyle(document.getElementById('updateBtn')).borderColor"
                                     ) == "rgb(138, 90, 0)"  # the --warn token, not a new colour
            assert ann.page.evaluate("() => document.getElementById('updateBtn').offsetHeight") >= 44
            runner.snap = {"state": "current", "can_update": False, "message": "SmoothCast is up to date"}
            btn.filter(has_text="Up to date").wait_for(timeout=15000)
            quiet = ann.page.evaluate(STYLE)
            assert quiet["anim"] == "none" and quiet["shadow"] == "none" and not quiet["ready"], quiet
            assert not runner.calls, runner.calls
            ann.assert_clean()
    finally:
        room.close()


def test_reduced_motion_keeps_the_ready_offer_but_stops_the_glow(monkeypatch):
    room, runner = _room(monkeypatch, dict(READY))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.page.emulate_media(reduced_motion="reduce")
            btn = ann.page.locator("#updateBtn")
            btn.filter(has_text="Update and restart page").wait_for(timeout=15000)
            calm = ann.page.evaluate(STYLE)
            assert calm["anim"] == "none" and calm["ready"] == "ready" and not calm["disabled"], calm
            ann.assert_clean()
    finally:
        room.close()


def test_install_shows_progress_and_a_host_drop_stays_calm_not_an_alarm(monkeypatch):
    room, runner = _room(monkeypatch, dict(READY))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            btn = ann.page.locator("#updateBtn")
            btn.filter(has_text="Update and restart page").wait_for(timeout=15000)
            runner.snap = {"state": "updating", "message": "Installing", "target_version": "9.9.9"}
            btn.filter(has_text="Updating").wait_for(timeout=15000)
            busy = ann.page.evaluate(STYLE)
            assert busy["disabled"] and busy["anim"] == "none" and not busy["ready"], busy
            runner.snap = {"state": "restarting", "message": "Restarting", "target_version": "9.9.9"}
            btn.filter(has_text="Restarting").wait_for(timeout=15000)

            # The host goes away mid-restart: every room request is refused.
            refused = []
            api = lambda url: url.startswith(room.origin + "/api/")  # noqa: E731

            def refuse(route):
                refused.append(route.request.url)
                route.abort("connectionrefused")

            ann.page.route(api, refuse)
            room.server.stopping.set()
            assert ann.page.evaluate("() => updateRolloverExpected()")
            wait = 0
            while len([u for u in refused if u.endswith("/api/update")]) < 2 and wait < 120:
                ann.page.wait_for_timeout(250)
                wait += 1
            assert [u for u in refused if u.endswith("/api/update")], "the update poll must have failed"
            ann.page.wait_for_timeout(1500)  # let the failed read render
            assert btn.inner_text().strip() == "Restarting…", btn.inner_text()
            assert btn.is_disabled()
            assert ann.page.locator("#recoveryStrip").is_hidden(), "an expected restart must not raise the alarm strip"
            assert ann.page.locator("#errorDash").inner_text().strip() == ""
            # Control: once the page no longer expects the rollover the strip shows, update-worded.
            ann.page.evaluate("() => { window.scUpdateSnapshot = null; scReloadWhenBack.pending = false; }")
            ann.page.locator("#recoveryStrip").wait_for(state="visible", timeout=30000)
            line = ann.page.locator("#recoveryLine").inner_text()
            assert "Restarting for an update to 9.9.9" in line and "Can't reach" not in line, line
            assert "back shortly" in ann.page.locator("#recoveryDetail").text_content()
            assert not runner.calls
            room.server.stopping.clear()
            ann.page.unroute(api, refuse)
            assert not ann.errors, ann.errors
    finally:
        room.close()
