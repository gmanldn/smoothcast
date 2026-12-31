"""#2070: typo-tolerant external query stays bounded and injection-safe."""
from __future__ import annotations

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
