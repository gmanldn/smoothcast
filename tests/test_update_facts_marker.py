"""A corrupt staged-candidate marker means 'no staged candidate', never an exception (#6580)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import update_facts as uf  # noqa: E402

COMMIT = "c" * 40
GOOD = {"commit": COMMIT, "qualified": True, "candidate_identity": "v2.8.0+gcccccccccccc"}


def stage(tmp_path: Path, text: str) -> Path:
    (tmp_path / COMMIT[:12]).mkdir()
    (tmp_path / "staged.json").write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("text", ["[" * 100_000, "[" * 30_000, '{"a":' * 8_000, '{"a":' * 50_000, " " * 2_000_000 + "{}",
                                  '{"commit": "' + "c" * 2_000_000 + '"}'])
def test_corrupt_or_oversized_marker_is_no_staged_candidate(tmp_path, text):
    root = stage(tmp_path, text)
    assert uf._staged_candidate(root) == (None, None, None, None)
    label = uf.candidate_label_for(root, COMMIT)
    assert label is None or isinstance(label, str)


def test_an_oversized_marker_is_refused_even_when_its_content_is_valid(tmp_path):
    root = stage(tmp_path, json.dumps(GOOD) + " " * 70_000)
    assert uf._staged_candidate(root) == (None, None, None, None)


def test_a_valid_marker_still_reads(tmp_path):
    root = stage(tmp_path, json.dumps(GOOD))
    assert uf._staged_candidate(root)[:2] == (COMMIT, True)
    assert uf.candidate_label_for(root, COMMIT) == "v2.8.0+gcccccccccccc"
