"""The committed planner matrix is what the product decides for real files (#9202)."""
from __future__ import annotations

from pathlib import Path
from runpy import run_path

import pytest

import media_corpus as corpus

media_corpus = corpus.media_corpus  # the fixture
ROOT = Path(__file__).resolve().parents[1]

# One corpus build, then a few hundred planner runs.
pytestmark = [pytest.mark.integration, pytest.mark.timeout(600)]


def test_the_committed_page_is_what_the_planner_decides(media_corpus):
    matrix = run_path(str(ROOT / "scripts" / "ci" / "render_playback_matrix.py"))
    page = matrix["render"](media_corpus)
    assert "unknown" not in page
    assert page == matrix["REPORT"].read_text("utf-8"), "Regenerate the matrix using --write"
