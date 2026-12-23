"""Extra branch coverage for the Founders page config validator and renderer (#758)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import funding

GOOD = "https://buy.stripe.com/abc123"
SPONSORS = "https://github.com/sponsors/gmanldn"


@pytest.mark.parametrize("url,expected", [
    (GOOD, GOOD), ("  " + GOOD + "  ", GOOD), ("https://buy.stripe.com:443/x", "https://buy.stripe.com:443/x"),
    ("https://BUY.STRIPE.COM/x", "https://BUY.STRIPE.COM/x"),
    ("http://buy.stripe.com/x", None), ("https://buy.stripe.com", None), ("https://buy.stripe.com/", None),
    ("https://buy.stripe.com/x?prefilled=1", None), ("https://buy.stripe.com/x#frag", None),
    ("https://user@buy.stripe.com/x", None), ("https://user:pw@buy.stripe.com/x", None),
    ("https://buy.stripe.com:8443/x", None), ("https://buy.stripe.com:bad/x", None),
    ("https://buy.stripe.com.evil.example/x", None), ("https://evil.example/buy.stripe.com/x", None),
    ("https://evil.example/x", None), ("ftp://buy.stripe.com/x", None), ("javascript:alert(1)", None),
    ("//buy.stripe.com/x", None), ("", None), ("   ", None), (None, None), (5, None), (b"https://buy.stripe.com/x", None),
    ("https://[::1/x", None),
])
def test_stripe_link(url, expected):
    assert funding.stripe_link(url) == expected


@pytest.mark.parametrize("url,expected", [
    (SPONSORS, SPONSORS), (SPONSORS + "/", SPONSORS + "/"), (" " + SPONSORS + " ", SPONSORS),
    ("https://github.com/sponsors/other", None), ("https://github.com/sponsors/gmanldn/extra", None),
    ("https://github.com/sponsors/gmanldn?x=1", None), ("http://github.com/sponsors/gmanldn", None),
    ("https://gist.github.com/sponsors/gmanldn", None), ("https://github.com/sponsors/gmanldnx", None),
    ("https://github.com/sponsors/gmanldn#a", None), (None, None), ("", None),
])
def test_sponsors_link(url, expected):
    assert funding.sponsors_link(url) == expected


def test_clean_config_defaults_for_garbage():
    empty = {"once": {}, "monthly": {}, "custom": None, "sponsors": None}
    for raw in (None, [], "x", 5, {}, {"once": "no", "monthly": [], "custom": 3, "sponsors": {}}):
        assert funding.clean_config(raw) == empty


def test_clean_config_keeps_only_valid_preset_links():
    raw = {"once": {"5": GOOD, "10": "http://buy.stripe.com/x", "99": GOOD, "25": GOOD, 50: GOOD},
           "monthly": {"5": GOOD, "50": GOOD, "10": 7},
           "custom": GOOD, "sponsors": SPONSORS}
    cfg = funding.clean_config(raw)
    assert cfg["once"] == {5: GOOD, 25: GOOD}               # unknown amount, bad scheme, int key dropped
    assert cfg["monthly"] == {5: GOOD}
    assert cfg["custom"] == GOOD and cfg["sponsors"] == SPONSORS


def test_render_unconfigured_is_disabled_and_says_so():
    page = funding.render_page()
    assert page == funding.render_page({})
    assert "not set up yet" in page and "Nothing is charged" in page
    assert "<a " not in page.split("<main>")[1]
    assert page.count("not available yet") == len(funding.ONCE_PRESETS) + 1 + len(funding.MONTHLY_PRESETS) + 1
    assert funding.TAGLINE in page
    assert "default-src 'none'" in page and 'lang="en"' in page


def test_render_configured_links_are_anchors_with_safe_rel():
    page = funding.render_page({"once": {"10": GOOD}, "monthly": {"5": GOOD}, "custom": GOOD, "sponsors": SPONSORS})
    assert "not set up yet" not in page
    assert page.count('rel="noopener noreferrer"') == 4
    assert f'href="{GOOD}">£10 once</a>' in page and f'href="{SPONSORS}">GitHub Sponsors</a>' in page
    assert "£5 once · not available yet" in page
    assert "Monthly (never preselected)" in page


def test_render_one_valid_link_turns_off_the_unconfigured_note():
    assert "not set up yet" not in funding.render_page({"sponsors": SPONSORS})
    assert "not set up yet" in funding.render_page({"sponsors": "https://evil.example/"})


def test_render_never_emits_unvalidated_urls():
    page = funding.render_page({"once": {"5": "javascript:alert(1)"}, "custom": "https://evil.example/x"})
    assert "javascript:" not in page and "evil.example" not in page


def test_control_escapes_label_and_url():
    out = funding._control("<b>&", 'https://x/"y')
    assert "&lt;b&gt;&amp;" in out and "&quot;" in out and "<b>" not in out
    off = funding._control("<i>", None)
    assert "&lt;i&gt;" in off and 'aria-disabled="true"' in off and "<a " not in off


def test_main_reads_config_file_and_default(tmp_path, capsys):
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"custom": GOOD}), encoding="utf-8")
    assert funding.main([str(cfg)]) == 0
    assert f'href="{GOOD}"' in capsys.readouterr().out
    assert funding.main([]) == 0
    assert "not set up yet" in capsys.readouterr().out


def test_main_uses_sys_argv_when_not_given(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["funding"])
    assert funding.main() == 0
    assert "SmoothCast Founders" in capsys.readouterr().out


def test_main_propagates_unreadable_config(tmp_path):
    with pytest.raises(FileNotFoundError):
        funding.main([str(tmp_path / "missing.json")])
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        funding.main([str(bad)])
