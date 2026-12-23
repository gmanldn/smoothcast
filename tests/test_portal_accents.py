"""The page's accent literal is computed once per distinct input set (cost lead on GET /)."""
import json

import accent
import design_tokens
import portal
import portal_accents


def _fresh():
    return json.dumps(json.dumps(design_tokens.web_accents(), separators=(",", ":")))


def test_literal_is_identical_to_the_uncached_computation():
    assert portal_accents.literal() == _fresh()
    assert portal_accents.literal() == _fresh()  # a hit returns the same bytes


def test_repeat_calls_do_not_rerun_the_contrast_search(monkeypatch):
    expected = portal_accents.literal()
    monkeypatch.setattr(design_tokens, "web_accents",
                        lambda: (_ for _ in ()).throw(AssertionError("recomputed")))
    assert portal_accents.literal() == expected


def test_changed_presets_invalidate(monkeypatch):
    before = portal_accents.literal()
    extra = accent.PRESETS + (("zz-test", "Test", "#123456"),)
    monkeypatch.setattr(accent, "PRESETS", extra)
    changed = portal_accents.literal()
    assert changed != before and "zz-test" in changed
    monkeypatch.undo()
    assert portal_accents.literal() == before


def test_changed_scheme_colours_invalidate(monkeypatch):
    before = portal_accents.literal()
    dark = dict(design_tokens.SCHEMES["dark"], bg="#101010")
    monkeypatch.setattr(design_tokens, "SCHEMES", {**design_tokens.SCHEMES, "dark": dark})
    assert portal_accents.literal() == _fresh()
    monkeypatch.undo()
    assert portal_accents.literal() == before


def test_page_bytes_match_the_uncached_literal(monkeypatch):
    cached = portal._page()
    monkeypatch.setattr(portal_accents, "literal", _fresh)
    assert portal._page() == cached
    assert _fresh().encode() in cached
