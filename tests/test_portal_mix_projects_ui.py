"""Named project pane integration (#6851)."""
from __future__ import annotations

import os

import pytest

import portal
import portal_mix_project_ui
import portal_mix_projects
import ui_tokens
from test_portal import PortalRig

OPT_IN = os.environ.get("SMOOTHCAST_BROWSER_SMOKE") == "1"


def test_project_pane_is_in_shared_navigation_and_uses_confirmed_api_states():
    page = portal._page_template()
    nav = ui_tokens.web_room_nav_html()
    assert 'href="#projectsPanel"' in nav
    assert '<section id="projectsPanel" aria-labelledby="projectsHeading">' in page
    assert "__SC_PROJECT_PANEL__" not in page
    assert "A saved message appears only after SmoothCast confirms the current revision" in page
    for operation in ('op:"list"', 'op:"get"', 'op:"switch"',
                      'op:"create"', 'op:"rename"', 'op:"save"', 'op:"apply"'):
        assert operation in portal_mix_project_ui.JS
    assert 'op:"switch",id,base_revision:d.project.revision' in portal_mix_project_ui.JS
    assert "This project changed while opening" in portal_mix_project_ui.JS
    assert 'op:"save_media"' in portal_mix_project_ui.JS
    assert 'id="projectSaveMediaButton"' in portal_mix_project_ui.HTML
    assert 'id="projectMediaList"' in portal_mix_project_ui.HTML
    assert 'queue_revision:observedQueue' in portal_mix_project_ui.JS
    assert "Select items in Up Next first" in portal_mix_project_ui.HTML
    assert "projectApplyChoicesButton" in portal_mix_project_ui.HTML
    assert "in one save" in portal_mix_project_ui.HTML
    assert "preferred_subtitle_languages" in portal_mix_project_ui.JS
    assert "compressor_preset" in portal_mix_project_ui.JS
    assert "No replacement was selected" in portal_mix_project_ui.JS
    assert "Playback was not changed" in portal_mix_project_ui.JS
    assert 'id="projectHeaderControl"' in portal._page_template()
    assert 'id="projectHeaderSelect"' in portal._page_template()
    assert 'id="projectHeaderEdit"' in portal._page_template()
    assert 'title="Open a saved project" disabled hidden' in page
    assert '#projectHeaderSelect[hidden]{display:none}' in portal_mix_project_ui.CSS
    assert 'headerList.hidden=!projects.length' in portal_mix_project_ui.JS
    assert 'new Option("Choose project","")' in portal_mix_project_ui.JS
    assert 'clip-path:inset(50%)' in portal_mix_project_ui.CSS
    assert 'headerList?.addEventListener("change"' in portal_mix_project_ui.JS
    assert 'new MutationObserver' in portal_mix_project_ui.JS
    assert ".project-header-edit-compact{display:inline}" in portal_mix_project_ui.CSS


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_host_can_create_rename_and_reopen_a_project_without_playback(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix-projects.json")
    portal_mix_projects._STORE.clear()
    rig = PortalRig()
    rig.server.pin_required = False
    rig.server.is_host_client = lambda _address: True
    rig.server.status_snapshot = lambda: {
        "queue": [{"id": "project-media", "title": "Short film", "duration": 60}],
        "queue_revision": 1,
    }
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Host")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for(state="visible")
                page.locator('nav a[href="#projectsPanel"]').click()
                page.locator("#projectStatus").get_by_text("No projects saved yet.").wait_for()
                assert page.locator("#projectHeaderSelect").is_hidden()
                assert page.locator("#projectHeaderEdit").inner_text() == "New project"
                page.locator("#projectHeaderEdit").click()
                page.locator("#projectsPanel").wait_for(state="visible")
                page.wait_for_function("() => document.getElementById('hostSettingsStatus')?.textContent.includes('Saved on this computer')")
                page.locator("#projectCreateName").fill("Night Mix")
                page.locator("#projectCreateButton").click()
                page.locator("#projectStatus").get_by_text("Saved “Night Mix” · revision 1.").wait_for()
                assert page.locator("#projectHeaderSelect").is_visible()
                assert page.locator("#projectHeaderEdit").inner_text() == "Projects"
                page.locator("#projectRenameName").fill("Late Night")
                page.locator("#projectSaveButton").click()
                page.locator("#projectStatus").get_by_text("Saved “Late Night” · revision 2.").wait_for()
                page.locator("#projectCreateName").fill("Morning Mix")
                page.locator("#projectCreateButton").click()
                page.locator("#projectStatus").get_by_text("Saved “Morning Mix” · revision 1.").wait_for()
                page.reload(wait_until="domcontentloaded")
                page.locator("#dashboard").wait_for(state="visible")
                page.locator('nav a[href="#projectsPanel"]').click()
                page.locator("#projectStatus").get_by_text("Opened “Morning Mix”", exact=False).wait_for()
                assert page.locator("#projectSelect option").filter(has_text="Late Night").count() == 1
                assert page.locator("#projectHeaderControl").is_visible()
                assert page.locator("#projectHeaderSelect option").filter(has_text="Late Night").count() == 1
                assert page.locator("#projectContents").inner_text().startswith("0 saved media references")
                assert "saved audio choices" in page.locator("#projectContents").inner_text()
                assert "saved caption choices" in page.locator("#projectContents").inner_text()
                page.locator("#projectHeaderSelect").select_option(label="Late Night")
                page.locator("#projectStatus").get_by_text("Opened “Late Night”", exact=False).wait_for()
                assert "revision 2" in page.locator("#projectStatus").inner_text()
                assert page.locator("#projectSelect").input_value() == page.locator("#projectHeaderSelect").input_value()
                assert "revision 2" in page.locator("#projectHeaderStatus").inner_text()
                page.locator("#projectHeaderEdit").click()
                page.locator("#projectsPanel").wait_for(state="visible")
                page.locator('nav a[href="#queuePanel"]').click()
                page.get_by_label("Select Short film for queue management").check()
                page.locator('nav a[href="#projectsPanel"]').click()
                page.locator("#projectSaveMediaButton").click()
                page.locator("#projectStatus").get_by_text("Saved 1 selected media reference · revision 3.").wait_for()
                assert page.locator("#projectMediaList").get_by_text(
                    "Short film · available in Up Next").is_visible()
                page.locator("#projectSaveChoicesButton").click()
                page.locator("#projectStatus").get_by_text("Saved current Audio and Captions choices · revision 4.").wait_for()
                page.locator("#projectApplyChoicesButton").click()
                page.locator("#projectStatus").get_by_text("Applied saved Audio and Captions choices · revision 4.").wait_for()
                page.locator("#projectRenameName").fill("Unsaved name")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#projectSelect").select_option(label="Morning Mix")
                page.locator("#projectStatus").get_by_text("Opened “Morning Mix”", exact=False).wait_for()
                assert not errors, errors
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_two_projects_reopen_after_the_portal_server_restarts(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix-projects.json")
    portal_mix_projects._STORE.clear()
    rig = PortalRig()
    rig.server.pin_required = False
    rig.server.is_host_client = lambda _address: True
    rig.server.status_snapshot = lambda: {"queue": [], "queue_revision": 1}
    browser = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            first = browser.new_context(service_workers="block")
            page = first.new_page()
            origin = f"http://{rig.host}"
            allowed_origin = [origin]
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(allowed_origin[0] + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Host")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            page.locator('nav a[href="#projectsPanel"]').click()
            page.wait_for_function("() => document.getElementById('hostSettingsStatus')?.textContent.includes('Saved on this computer')")
            for name in ("First project", "Second project"):
                page.locator("#projectCreateName").fill(name)
                page.locator("#projectCreateButton").click()
                page.locator("#projectStatus").get_by_text(
                    f"Saved “{name}” · revision 1.").wait_for()
            before_restart = portal_mix_projects.shared_store()
            ids = {project["name"]: project["id"] for project in before_restart.list()}
            current_id = before_restart.current_id()
            assert current_id == ids["Second project"]
            assert before_restart.save_media(ids["First project"], 1, ["gone-film"])["status"] == "saved"

            first.close()
            rig.close()
            portal_mix_projects._STORE.clear()
            rig = PortalRig()
            rig.server.pin_required = False
            rig.server.is_host_client = lambda _address: True
            rig.server.status_snapshot = lambda: {
                "queue": [{"id": "other-film", "title": "Other film", "duration": 60}], "queue_revision": 1}

            second = browser.new_context(service_workers="block")
            page = second.new_page()
            origin = f"http://{rig.host}"
            allowed_origin[0] = origin
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Host")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            page.locator('nav a[href="#projectsPanel"]').click()
            page.locator("#projectStatus").get_by_text("Opened “Second project”", exact=False).wait_for()
            assert page.locator("#projectSelect").input_value() == current_id
            for name in ("First project", "Second project"):
                assert page.locator("#projectSelect option").filter(has_text=name).count() == 1
            posts, dispatched = [], len(rig.calls)
            page.on("request", lambda request: posts.append(request.url[len(origin):])
                    if request.method == "POST" else None)
            page.locator("#projectSelect").select_option(label="First project")
            page.locator("#projectStatus").get_by_text("Opened “First project”", exact=False).wait_for()
            assert page.locator("#projectSelect").input_value() == ids["First project"]
            # Missing media is said out loud, nothing stands in for it, and nothing starts.
            page.locator("#projectMissing").get_by_text(
                "1 saved media reference is unavailable in this room. No replacement was selected.").wait_for()
            assert page.locator("#projectMediaList li").all_inner_texts() == [
                "gone-film · unavailable in this room"]
            assert "Playback was not changed" in page.locator("#projectStatus").inner_text()
            assert portal_mix_projects.shared_store().get(ids["First project"])["media"] == ["gone-film"]
            # Anything the open set off has been sent once two frames and a fresh read have passed.
            page.evaluate("""async () => {
                for (let i = 0; i < 2; i++) await new Promise(resolve => requestAnimationFrame(resolve));
                await fetch('/api/status', {credentials: 'same-origin'});
            }""")
            assert set(posts) == {"/api/mix-projects"}, "opening a project only reads and selects it"
            assert rig.calls[dispatched:] == []
            second.close()
            browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_save_choices_reconciles_a_successful_write_when_its_reply_is_lost(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix-projects.json")
    portal_mix_projects._STORE.clear()
    rig = PortalRig()
    rig.server.pin_required = False
    rig.server.is_host_client = lambda _address: True
    rig.server.status_snapshot = lambda: {"queue": [], "queue_revision": 1}
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            lost = {"count": 0}
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Host")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            page.locator('nav a[href="#projectsPanel"]').click()
            page.wait_for_function("() => document.getElementById('hostSettingsStatus')?.textContent.includes('Saved on this computer')")
            page.locator("#projectCreateName").fill("Reply recovery")
            page.locator("#projectCreateButton").click()
            page.locator("#projectStatus").get_by_text('Saved “Reply recovery” · revision 1.').wait_for()

            def drop_save_reply(route):
                if route.request.post_data_json.get("op") == "save" and lost["count"] == 0:
                    response = route.fetch()
                    assert response.status == 200
                    lost["count"] += 1
                    route.abort("failed")
                else:
                    route.continue_()

            page.route("**/api/mix-projects", drop_save_reply)
            page.locator("#projectSaveChoicesButton").click()
            page.locator("#projectStatus").get_by_text("Delayed reply confirmed; playback was not changed.", exact=False).wait_for()
            assert lost["count"] == 1
            project = portal_mix_projects.shared_store().get(portal_mix_projects.shared_store().current_id())
            assert project["revision"] == 2
            assert project["mix"] and project["subtitle"]
            context.close()
            browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("refused", ["list", "get", "switch"])
def test_a_rate_limited_project_open_waits_and_succeeds(tmp_path, monkeypatch, refused):
    """#8990: a quick host can empty the mutation bucket; one 429 must not lose the choice."""
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix-projects.json")
    portal_mix_projects._STORE.clear()
    store = portal_mix_projects.shared_store()
    first = store.create("Night Mix", media=[])
    store.switch(first["project"]["id"], base_revision=first["project"]["revision"])
    rig = PortalRig()
    rig.server.pin_required = False
    rig.server.is_host_client = lambda _address: True
    rig.server.status_snapshot = lambda: {"queue": [], "queue_revision": 1}
    origin = f"http://{rig.host}"
    refusals = []

    def limit_once(route):
        if not refusals and route.request.post_data_json.get("op") == refused:
            refusals.append(refused)
            route.fulfill(status=429, headers={"Retry-After": "1"},
                          json={"ok": False, "error": "Too many room requests.", "code": "room.rate_limited"})
        else:
            route.continue_()

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            try:
                page = browser.new_context(service_workers="block").new_page()
                page.route("**/api/mix-projects", limit_once)
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Host")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for(state="visible")
                page.locator('nav a[href="#projectsPanel"]').click()
                page.locator("#projectStatus").get_by_text("Opened “Night Mix”", exact=False).wait_for()
                assert refusals == [refused]
            finally:
                browser.close()
    finally:
        rig.close()
