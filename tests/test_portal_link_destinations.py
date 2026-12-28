"""Link help sends the host to web Settings, not the retired desktop window (#3443, #2007)."""
import re

import portal
import portal_page_js
import settings_catalog


def _link_copy() -> str:
    js = portal_page_js.JS
    start = js.index("function updateLinkControls(){")
    end = js.index("function renderLinkJobs(", start)
    return js[start:end]


def test_link_help_never_points_at_desktop_preferences():
    copy = _link_copy()
    assert "desktop Preferences" not in copy
    assert "Preferences →" not in copy


def test_every_settings_destination_in_link_help_exists_on_the_served_page():
    copy = _link_copy()
    page = portal._page().decode("utf-8")
    found = re.findall(r"Settings → (Shared room|[A-Z][a-z]+)", copy)
    assert len(found) == copy.count("Settings →")
    destinations = set(found)
    assert destinations == {"Shared room", "Maintenance"}
    # Shared room holds the owner switches the page reports as link_owner_enabled.
    for key in ("portal_link_youtube", "portal_link_magnet"):
        assert settings_catalog.HOST_CONTROLS[key]["group"] == "Shared room"
    assert ">Maintenance</h4>" in page
    # The isolation launcher is set up from Maintenance on the host session.
    assert "Set up link isolation" in copy
    assert "<strong>Set up link isolation</strong>" in page and 'id="hostLinkSetup"' in page
