"""#2070: typo-tolerant external query stays bounded and injection-safe."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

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


def test_title_identity_rank_distinguishes_actual_title_from_mentions():
    assert fq.title_identity_rank("Open Film", "OPEN: Film") == 2
    assert fq.title_identity_rank("Open Film", "Open Film (2026)") == 1
    assert fq.title_identity_rank("Sherlok Holmes", "Sherlock Holmes") == 1
    assert fq.title_identity_rank("Open Film", "Open Film trailer") == 0
    assert fq.title_identity_rank("Open Film", "News about Open Film") == 0
    assert fq.title_identity_rank("Open Film", "Film Open") == 0
    assert fq.title_identity_rank("Open Film 2026", "Open Film 2025") == 0
    assert fq.title_identity_rank("", "Open Film") == 0
    assert fq.title_identity_rank("Open Film (2026)", "Open Film") == 1
    assert fq.title_identity_rank("Open Film (2026)", "Open Film (2025)") == 0
    assert fq.title_identity_rank("Blade Runner 2049", "Blade Runner") == 0   # a bare number may be the name
    assert fq.title_identity_rank("1917", "1917 (2019)") == 1 and fq.title_identity_rank("1917", "2019") == 0


@pytest.mark.parametrize("query, title", [
    ("matrix", "The Matrix (1999)"), ("the matrix", "Matrix"), ("matrix (1999)", "The Matrix"),
    ("matrix 1999", "The Matrix (1999)"), ("quiet place", "A Quiet Place (2018)"),
    ("spiderman", "Spider-Man (2002)"), ("spider man", "Spiderman"), ("the spiderman", "Spider-Man"),
    ("xmen", "X-Men (2000)"), ("x-men", "XMen"), ("spiderman 2", "Spider-Man 2 (2004)"),
    ("oceans eleven", "Ocean's Eleven (2001)"), ("ocean's eleven", "Oceans Eleven"),
    ("oceans eleven", "Ocean\u2019s Eleven"), ("the 2012", "2012"),
])
def test_an_article_apostrophe_or_joined_word_is_a_possible_match(query, title):
    """#10463: these filed the right film under "different title"."""
    assert fq.title_identity_rank(query, title) == 1


@pytest.mark.parametrize("query, title, rank", [
    ("alien", "Alien Resurrection (1997)", 0), ("matrix", "The Matrix Reloaded (2003)", 0),
    ("spiderman", "Spider-Man: Homecoming (2017)", 0), ("matrix (1999)", "The Matrix (2003)", 0),
    ("the blade runner 2049", "Blade Runner (1982)", 0), ("matrix", "Matrices", 0),
    ("the", "The Matrix (1999)", 0), ("the", "The The", 0), ("a", "The A", 0), ("the a", "A", 0),
    ("the", "Theatre", 0), ("the rapist", "Therapist", 0), ("a cross", "Across", 0), ("911", "9-11", 0),
    ("The The", "The The", 2), ("A", "A", 2), ("the matrix", "The Matrix", 2),
    ("spider man", "Spider-Man", 2), ("", "The", 0), ("...", "The", 0), (None, "The Matrix", 0),
])
def test_a_longer_title_or_a_bare_article_is_not_a_match(query, title, rank):
    assert fq.title_identity_rank(query, title) == rank


def test_title_order_moves_only_other_spellings_of_the_same_name():
    assert [fq.title_order("spiderman", title) for title in
            ("Spiderman", "Spiderman 2", "Spider-Man", "Spider-Man 2", "Sintel")] == [0, 1, 2, 4, 4]
    assert [fq.title_order("matrix", title) for title in
            ("Matrix", "The Matrix", "The Matrix Reloaded", "Sintel")] == [0, 1, 1, 4]


def test_a_failed_fetch_names_its_cause():
    """#8244: a failed fetch says why instead of only 'unavailable'."""
    assert links._curl_reason(6) == "could not resolve the address"
    assert links._curl_reason(127).startswith("sandbox launcher")
    assert links._curl_reason(99) == "curl exit 99"


def test_a_fetch_error_carries_the_cause(tmp_path):
    import sys
    import time
    import pytest
    # A portable stand-in: Python is the launcher and runs a "curl" that exits 6.
    script = tmp_path / "curl.py"
    script.write_text("raise SystemExit(6)\n")
    with pytest.raises(links.LinkError) as caught:
        links._https_fetch(sys.executable, str(script), "https://addon.example.org/x", 1000, lambda: False,
                             time.monotonic() + 5)
    assert "could not resolve the address" in str(caught.value)
