"""Independent cardinality audit for generated cross-pane walks."""
from collections import Counter
from itertools import permutations

import pytest
from browser_navigation_matrix import PANES, covering_walk, triple_batches, windows

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser]

def test_generated_journeys_cover_every_ordered_pair_and_triple_exactly_once():
    # Independently enumerate the required universe; fail on omissions or
    # duplicate counting, including at a batch boundary.
    for alphabet in (tuple("abcd"), PANES):
        assert len(alphabet) == len(set(alphabet))
        assert Counter(windows(covering_walk(alphabet, 2), 2)) == Counter(
            permutations(alphabet, 2))
        assert Counter(edge for batch in triple_batches(alphabet)
                       for edge in windows(batch, 3)) == Counter(
            permutations(alphabet, 3))
