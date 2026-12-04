"""#2070: typo-tolerant external query stays bounded and injection-safe."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import find_query as fq  # noqa: E402
import link_acquisition as links  # noqa: E402


def test_within_one_edit():
    assert fq.within_one_edit("holmes", "homes")
    assert fq.within_one_edit("holmes", "holmez")
    assert fq.within_one_edit("holmes", "hholmes")
    assert not fq.within_one_edit("holmes", "hlmes2x")
    assert not fq.within_one_edit("holmes", "holms2")


def test_short_terms_stay_exact():
    assert not fq.term_matches("cat", {"car"})
    assert fq.term_matches("sherlock", {"sherlok"})
    assert not fq.term_matches("homes", {"house"})


def test_clauses_are_fuzzy_only_for_safe_long_terms():
    assert fq.archive_clause("title", "Homes") == "title:homes~1"
    assert fq.archive_clause("title", "cat") == 'title:"cat"'
    assert fq.archive_clause("title", "ANDOR") == "title:andor~1"
    assert fq.archive_clause("title", "NOT") == 'title:"NOT"'


def test_misspelled_query_still_finds_the_archive_title():
    doc = {"identifier": "sh-1", "title": "Sherlock Holmes", "mediatype": "movies",
           "licenseurl": "https://creativecommons.org/publicdomain/zero/1.0/", "downloads": 3}
    raw = json.dumps({"response": {"docs": [doc]}}).encode()
    found = links.archive_candidates(raw, "sherlok homes")
    assert [r["archive_id"] for r in found] == ["sh-1"]
    assert links.archive_candidates(raw, "dracula") == []
