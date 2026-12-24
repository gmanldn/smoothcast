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


def test_long_queries_need_most_words_not_just_one():
    """#8145: 'Inside Number 9' must not return anything that merely mentions '9'."""
    import json
    docs = [{"identifier": ident, "title": title, "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
             "mediatype": "movies", "downloads": 1} for ident, title in (
        ("junk-nine", "Channel 9 news"), ("one-word", "Number stations"),
        ("two-words", "Inside Number stories"), ("all-words", "Inside Number 9 Public Domain Cut"))]
    raw = json.dumps({"response": {"docs": docs}}).encode()
    found = [row["archive_id"] for row in links.archive_candidates(raw, "Inside Number 9")]
    assert found == ["all-words", "two-words"]
    assert links._needed_terms(1) == links._needed_terms(2) == 1 and links._needed_terms(3) == 2 and links._needed_terms(5) == 4


def test_title_identity_rank_distinguishes_actual_title_from_mentions():
    assert fq.title_identity_rank("Open Film", "OPEN: Film") == 2
    assert fq.title_identity_rank("Open Film", "Open Film (2026)") == 1
    assert fq.title_identity_rank("Sherlok Holmes", "Sherlock Holmes") == 1
    assert fq.title_identity_rank("Open Film", "Open Film trailer") == 0
    assert fq.title_identity_rank("Open Film", "News about Open Film") == 0
    assert fq.title_identity_rank("Open Film", "Film Open") == 0
    assert fq.title_identity_rank("Open Film 2026", "Open Film 2025") == 0
    assert fq.title_identity_rank("", "Open Film") == 0


def test_cached_exact_title_displaces_contextual_hits_before_result_cap(monkeypatch):
    unrelated = [{"id": f"{i:040x}", "title": f"News about Open Film {i}"}
                 for i in range(1, 9)]
    exact = {"id": "a" * 40, "title": "Open Film"}
    monkeypatch.setattr(links, "_archive_search_results", lambda *args: unrelated)
    policy = dict(links.magnet_sources.DEFAULT_POLICY, result_limit=8)
    result = links._archive_search_command("launcher", "curl", "Open Film", lambda: False,
                                           policy=policy, cached=lambda *_: [exact])
    assert len(result) == 8
    assert result[0] == exact
    assert unrelated[-1] not in result
    payload = links.magnet_search_response(result, "Open Film")
    assert payload["results"] is result
    assert payload["title_matches"][exact["id"]] == 2
    assert payload["title_matches"][unrelated[0]["id"]] == 0


def test_archive_failure_names_its_cause():
    """#8244: a failed fetch says why instead of only 'unavailable'."""
    assert links._curl_reason(6) == "could not resolve archive.org"
    assert links._curl_reason(127).startswith("sandbox launcher")
    assert links._curl_reason(99) == "curl exit 99"


def test_archive_fetch_error_carries_the_cause(tmp_path):
    import sys
    import time
    import pytest
    # A portable stand-in: Python is the launcher and runs a "curl" that exits 6.
    script = tmp_path / "curl.py"
    script.write_text("raise SystemExit(6)\n")
    with pytest.raises(links.LinkError) as caught:
        links._archive_fetch(sys.executable, str(script), "https://archive.org/x", 1000, lambda: False,
                             time.monotonic() + 5)
    assert "could not resolve archive.org" in str(caught.value)
