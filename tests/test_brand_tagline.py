"""The product tagline is an owner-controlled branding contract."""
from html.parser import HTMLParser
from pathlib import Path

import pytest

import portal
import ui_tokens
import smoothcast_assets

ROOT = Path(__file__).resolve().parents[1]
TAGLINE = "Media, Automatically"


def test_canonical_tagline_in_splash_and_web_room():
    assert smoothcast_assets.TAGLINE == TAGLINE
    assert f"<strong>SmoothCast</strong><span>{TAGLINE}</span>" in portal._HTML
    assert f'<span class="site-tagline">{TAGLINE}</span>' in portal._HTML
    page = portal._page().decode("utf-8")
    header = page.split('id="appBar"', 1)[1].split("</header>", 1)[0]
    main = page.split("<main>", 1)[1].split("</main>", 1)[0]
    assert header.count(f'<span class="site-tagline">{TAGLINE}</span>') == 1
    assert header.index('<h1>SmoothCast</h1>') < header.index('class="site-tagline"')
    assert header.index('id="scVersion"') < header.index('class="site-tagline"')
    assert 'class="site-tagline"' not in main
    assert TAGLINE not in main
    assert page.count('class="site-tagline"') == 1
    assert "Media Engineered Beautifully - Automatically" not in page
    assert "__SC_TAGLINE__" not in portal._HTML
    assert "Cast beautifully" not in portal._HTML


def test_canonical_tagline_in_product_documentation():
    for path in ("README.md", "docs/PRODUCT.md", "docs/VISION.md",
                 "docs/SmoothCast_Manual.md"):
        assert TAGLINE in (ROOT / path).read_text(encoding="utf-8"), path


class _Markup(HTMLParser):
    """Collect semantic events from the fully assembled room page, not templates."""
    def __init__(self):
        super().__init__()
        self.events = []

    def handle_starttag(self, tag, attrs):
        self.events.append((tag, dict(attrs)))

    def handle_data(self, data):
        if data.strip():
            self.events.append(("#text", data.strip()))

    def handle_endtag(self, tag):
        self.events.append(("/" + tag, {}))


def _assert_room_structure(html):
    parser = _Markup()
    parser.feed(html)
    events = parser.events
    tags = [i for i, (tag, a) in enumerate(events)
            if isinstance(a, dict) and "site-tagline" in (a.get("class") or "").split()]
    assert len(tags) == 1, "one persistent tagline"
    start = next(i for i, (tag, a) in enumerate(events)
                 if tag == "header" and a.get("id") == "appBar")
    end = next(i for i in range(start + 1, len(events)) if events[i][0] == "/header")
    version = next(i for i, (tag, a) in enumerate(events)
                   if isinstance(a, dict) and a.get("id") == "scVersion")
    assert start < version < tags[0] < end, "tagline belongs beside the masthead version"
    assert events[tags[0] + 1] == ("#text", TAGLINE)
    assert events[tags[0] - 1][0] == "/div", "tagline follows the wordmark/version group"

    for item in ui_tokens.ROOM_SECTIONS:
        panel = item.get("web")
        if not panel or item.get("web_nav", True) is False:
            continue
        starts = [i for i, (tag, a) in enumerate(events)
                  if tag == "section" and a.get("id") == panel]
        assert len(starts) == 1, panel
        i = starts[0]
        title = events[i][1]["aria-labelledby"]
        for tag, a in events[i + 1:]:
            if tag == "h2":
                assert a.get("id") == title and "pane-title" in a.get("class", "").split(), panel
                break
            if panel == "homePanel" and tag == "#text" and a == "In Room:":
                continue
            assert tag in ("div", "span", "/span"), (panel, "content before title", tag, a)
            if tag in ("div", "span"):
                assert "hidden" not in a, (panel, "hidden title wrapper")
        else:
            pytest.fail(f"{panel} has no title")


def test_every_navigation_pane_is_title_first_and_masthead_is_unique():
    _assert_room_structure(portal._page().decode("utf-8"))


@pytest.mark.parametrize("mutation", ["duplicate", "misplaced", "pre-title"])
def test_room_structure_oracle_rejects_regressions(mutation):
    page = portal._page().decode("utf-8")
    tagline = f'<span class="site-tagline">{TAGLINE}</span>'
    if mutation == "duplicate":
        changed = page.replace(tagline, tagline + tagline, 1)
    elif mutation == "misplaced":
        changed = page.replace(tagline, "", 1).replace("<main>", "<main>" + tagline, 1)
    else:
        marker = '<section id="queuePanel" aria-labelledby="queueHeading">'
        changed = page.replace(marker, marker + "<button>Unexpected control</button>", 1)
    assert changed != page
    with pytest.raises(AssertionError):
        _assert_room_structure(changed)


def test_extracted_layout_occurs_once_after_identity_typography():
    from portal_page_finish_css import CSS as finish
    from portal_pane_identity_css import CSS as identity
    from portal_pane_layout_css import CSS as layout

    assert identity.endswith(layout) and identity.count(layout) == 1
    assert finish.count(identity) == 1
    assert identity.index("font-weight:850") < identity.index(".brand-text{flex-shrink:0}")
    assert layout.index("@media(max-width:560px)") < layout.index("@media(prefers-contrast:more)")
