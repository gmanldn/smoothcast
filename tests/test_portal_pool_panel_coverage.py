"""Static contract for the Media pane markup/script (no browser needed)."""
import re

import pytest

import portal_pool_panel as pp


@pytest.fixture(scope="module")
def html():
    return pp.panel_html()


def test_returns_same_non_empty_string(html):
    assert html and pp.panel_html() is html


def test_balanced_top_level_blocks(html):
    for tag in ("style", "script", "section"):
        assert html.count(f"<{tag}") == html.count(f"</{tag}>") == 1


@pytest.mark.parametrize("kind", ["Video", "Music", "Pictures", "Other"])
def test_each_category_has_tab_count_and_glyph(html, kind):
    assert f'id="mediaTab{kind}"' in html
    assert f'id="mediaCount{kind}"' in html
    assert f'id="mediaGlyph{kind}"' in html
    assert f'data-kind="{kind.lower()}"' in html


def test_only_first_tab_selected_and_tabbable(html):
    from html.parser import HTMLParser

    class Tabs(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tabs = []

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if tag == "button" and attributes.get("role") == "tab":
                assert len(attributes) == len(attrs), "duplicate tab attributes"
                self.tabs.append(attributes)

    parser = Tabs()
    parser.feed(html.split("</style>", 1)[1].split("<script>", 1)[0])
    assert [tab["id"] for tab in parser.tabs] == [
        "mediaTabVideo", "mediaTabMusic", "mediaTabPictures", "mediaTabOther"]
    for index, (tab, kind) in enumerate(zip(parser.tabs, ("video", "music", "pictures", "other"))):
        assert tab["data-kind"] == kind
        assert tab["type"] == "button" and tab["aria-controls"] == "mediaList"
        assert tab["aria-selected"] == ("true" if index == 0 else "false")
        assert tab.get("tabindex", "0") == ("0" if index == 0 else "-1")
        assert tab.get("title", "").strip()


def test_no_external_assets(html):
    assert not re.search(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//""", html)
    assert "@import" not in html
    assert not re.search(r"url\(\s*['\"]?(?:https?:)?//", html)


def test_text_is_never_injected_as_html(html):
    script = html.split("<script>", 1)[1]
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in script


def test_every_getElementById_target_exists(html):
    script = html.split("<script>", 1)[1]
    ids = set(re.findall(r'\$\("([A-Za-z]+)"\)', script))
    ids |= set(re.findall(r'getElementById\("([A-Za-z]+)"\)', script))
    ids.discard("dashboard")          # supplied by the host page
    for ident in ids:
        assert f'id="{ident}"' in html, ident


def test_unavailable_rows_say_why_and_nothing_autoplays(html):
    assert "Unavailable · " in html
    assert "never downloads in the background" in html
    assert "/api/pool" in html


def test_empty_states_and_pagination_wired(html):
    for kind in ("video", "music", "pictures", "other"):
        assert f"{kind}:" in html
    assert 'id="mediaMore"' in html and "hidden" in html
    assert "AbortController" in html     # superseded loads are cancelled
