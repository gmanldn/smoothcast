"""Boundary and malformed-input coverage for search_query (pure)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import search_query as sq


@pytest.mark.parametrize("raw,expected", [
    (None, ""), ("", ""), (0, ""), ("  Hello \t World \n", "hello world"),
    ("Café NAÏVE", "cafe naive"), ("ＡＢＣ", "abc"),
    ("Straße", "strasse"),
])
def test_normalise(raw, expected):
    assert sq.normalise(raw) == expected


def test_normalise_caps_length_before_folding():
    assert sq.normalise("a" * (sq.MAX_QUERY + 50)) == "a" * sq.MAX_QUERY


def test_parse_extracts_filters_and_terms():
    q = sq.parse('Kind:film artist:"Björk Guð" year:1990s The Matrix')
    assert q.filters == {"kind": "film", "artist": "bjork gud", "year": "1990s"}
    assert q.terms == ["the", "matrix"]
    assert q.text == "the matrix"


def test_parse_last_duplicate_filter_wins_and_empty_quoted_value():
    q = sq.parse('on:tv on:"" x')
    assert q.filters == {"on": ""}
    assert q.terms == ["x"]


@pytest.mark.parametrize("raw", [None, "", "   ", "___", "!!!"])
def test_parse_empty_inputs(raw):
    q = sq.parse(raw)
    assert q.terms == [] and q.filters == {} and q.text == ""


def test_parse_ignores_unknown_filter_key_as_terms():
    q = sq.parse("genre:rock")
    assert q.filters == {}
    assert q.terms == ["genre", "rock"]


def test_parse_filter_beyond_length_cap_is_dropped():
    q = sq.parse("x" * sq.MAX_QUERY + " kind:film")
    assert q.filters == {}


@pytest.mark.parametrize("value,expected", [
    ("1999", (1999, 1999)), ("1990s", (1990, 1999)), (" 2000 ", (2000, 2000)),
    ("199", None), ("19999", None), ("1990ss", None), ("abcd", None), ("", None),
    ("1990-1999", None),
])
def test_year_range(value, expected):
    assert sq.year_range(value) == expected


def test_fts_expression_quotes_and_prefixes_last_only():
    assert sq.fts_expression([]) == ""
    assert sq.fts_expression(["a", "b"]) == '"a" "b"*'
    assert sq.fts_expression(["a", "b"], prefix_last=False) == '"a" "b"'


def test_fts_expression_with_parsed_hostile_text_has_no_bare_operators():
    q = sq.parse('foo OR "bar" NEAR* (baz) -qux')
    expr = sq.fts_expression(q.terms)
    assert all(tok.startswith('"') for tok in expr.split())


@pytest.mark.parametrize("text,expected", [
    ("ab", set()), ("", set()), ("abc", {"abc"}),
    ("a b c", {"abc"}), ("Café", {"caf", "afe"}),
])
def test_trigrams(text, expected):
    assert sq.trigrams(text) == expected
