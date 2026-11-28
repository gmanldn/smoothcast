import re

import pytest

import funding

ST = "https://buy.stripe.com/abc123"


def test_missing_config_disables_everything_honestly():
    page = funding.render_page(None)
    assert "<a " not in page and page.count("not available yet") == 9
    assert "not set up yet" in page and "success" not in page.lower()


def test_correct_once_and_monthly_links_render_and_stay_separate():
    page = funding.render_page({"once": {"10": ST + "1"}, "monthly": {"5": ST + "2"}})
    assert f'href="{ST}1"' in page and f'href="{ST}2"' in page
    assert page.index(ST + "1") < page.index("Monthly") < page.index(ST + "2")
    assert not re.search(r"\b(checked|selected)\b|<input|<option", page)


@pytest.mark.parametrize("bad", [
    "http://buy.stripe.com/x", "https://evil.example/x", "https://buy.stripe.com.evil.io/x",
    "https://u:p@buy.stripe.com/x", "https://buy.stripe.com:8443/x", "javascript:alert(1)",
    "https://buy.stripe.com/x?redirect=https://evil", "https://buy.stripe.com/x#f", "", None, 5,
])
def test_malicious_or_invalid_stripe_urls_rejected(bad):
    assert funding.stripe_link(bad) is None
    assert funding.clean_config({"once": {"5": bad}})["once"] == {}


def test_sponsors_allowlist():
    assert funding.sponsors_link("https://github.com/sponsors/gmanldn")
    assert not funding.sponsors_link("https://github.com/sponsors/other")
    assert not funding.sponsors_link("https://github.com/sponsors/gmanldn?x=1")


def test_page_makes_no_background_requests():
    page = funding.render_page({"once": {"5": ST}, "sponsors": "https://github.com/sponsors/gmanldn"})
    assert not re.search(r"<(script|img|link|iframe|form)\b|src=|@import|url\(", page)
    assert "default-src 'none'" in page


def test_non_dict_config_is_safe():
    assert funding.clean_config("nope")["once"] == {}
