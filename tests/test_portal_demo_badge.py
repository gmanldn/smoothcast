"""#454: the web remote shows a DEMO badge only on a genuine isolated demo host."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import demo_mode
import portal

TOKEN = "ab" * 32


class _DemoBadgeCounter(HTMLParser):
    """Count real badge spans, ignoring matching text in stylesheets."""

    def __init__(self):
        super().__init__()
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "span" and "sc-demo" in dict(attrs).get("class", "").split():
            self.count += 1


def _demo_badge_count(page: str) -> int:
    parser = _DemoBadgeCounter()
    parser.feed(page)
    parser.close()
    return parser.count


@pytest.fixture
def demo_env(tmp_path, monkeypatch):
    (tmp_path / demo_mode.MARKER).write_text(TOKEN, encoding="ascii")
    monkeypatch.setenv(demo_mode.ENV, "1")
    monkeypatch.setenv(demo_mode.TOKEN_ENV, TOKEN)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def test_no_badge_and_no_placeholder_on_a_normal_host(monkeypatch):
    monkeypatch.delenv(demo_mode.ENV, raising=False)
    page = portal._page().decode()
    assert _demo_badge_count(page) == 0
    assert "SC_DEMO" not in page and ">DEMO<" not in page


def test_badge_appears_on_the_room_page_of_a_verified_demo_host(demo_env):
    page = portal._page().decode()
    assert _demo_badge_count(page) == 1 and ">DEMO</span>" in page
    assert "<!--SC_DEMO-->" not in page


def test_a_forged_environment_without_the_private_marker_gets_no_badge(tmp_path, monkeypatch):
    monkeypatch.setenv(demo_mode.ENV, "1")
    monkeypatch.setenv(demo_mode.TOKEN_ENV, TOKEN)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))  # no marker file written
    assert _demo_badge_count(portal._page().decode()) == 0


def test_badge_detection_ignores_stylesheet_selector_text():
    assert _demo_badge_count("<style>.brand .sc-demo { color: red }</style>") == 0
    assert _demo_badge_count('<span class="sc-demo">DEMO</span>') == 1


def test_badge_text_is_static_markup_with_no_user_controlled_content(demo_env):
    badge = portal._demo_badge()
    assert badge.startswith("<span") and badge.endswith("</span>")
    assert "<script" not in badge and "{" not in badge


def test_both_page_templates_carry_the_marker_once_each():
    assert portal._HTML.count("<!--SC_DEMO-->") == 1
    assert portal._NODES_HTML.count("<!--SC_DEMO-->") == 1
