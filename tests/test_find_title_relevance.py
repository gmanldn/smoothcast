"""Find relevance tolerates a compound boundary without asserting identity."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from find_query import title_identity_rank, title_relevance_rank


@pytest.mark.parametrize("query,title,rank", [
    ("kings man", "Kingsman", 1),
    ("kings man", "Kingsman: The Secret Service", 1),
    ("kings man", "Kingsman: The Golden Circle", 1),
    ("kings man", "The King's Man", 1),
    ("kingsman", "The King’s Man", 1),
    ("The King's Man", "Kingsman: The Secret Service", 1),
    ("Kingsman", "KINGSMAN", 2),
    ("open film", "Open Film trailer", 1),
    ("kings man", "Man of Kings", 0),
    ("kings man", "Kings of the Mountain", 0),
    ("kings man", "Kingsmanlike", 0),
    ("kings man", "Kingdoms", 0),
    ("a b", "ab", 0),
    ("ab cd", "abcd", 0),
    ("abc def ghi jkl", "abcdef ghijkl", 0),
    ("the", "Theatre", 0),
    ("", "Kingsman", 0),
    (None, "Kingsman", 0),
    ("kings man", "x" * 201, 0),
])
def test_title_relevance_boundaries(query, title, rank):
    assert title_relevance_rank(query, title) == rank


def test_relevance_does_not_upgrade_legacy_identity():
    assert title_relevance_rank("kings man", "Kingsman: The Secret Service") == 1
    assert title_identity_rank("kings man", "Kingsman: The Secret Service") == 0
