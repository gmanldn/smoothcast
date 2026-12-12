"""Behaviour guards for queue search/filter visibility and summary (src/queue_visibility.py)."""
from __future__ import annotations

import pytest

from queue_visibility import refresh_queue_visibility


class _Widget:
    def __init__(self):
        self.visible = None
        self.text = None

    def set_visible(self, value):
        self.visible = value

    def set_text(self, value):
        self.text = value


class _Search(_Widget):
    def __init__(self, text=""):
        super().__init__()
        self._query = text

    def get_text(self):
        return self._query


class _Window:
    def __init__(self, queue, query="", durations=None, matches=None):
        self.queue = list(queue)
        self.queue_durations = dict(durations or {})
        self.queue_search = _Search(query)
        self.queue_empty = _Widget()
        self.queue_no_matches = _Widget()
        self.queue_scroller = _Widget()
        self.queue_summary = _Widget()
        self._matches = matches if matches is not None else (lambda p: True)
        self.calls = []

    def _queue_row_matches(self, path):
        self.calls.append(path)
        return self._matches(path)


def _states(w):
    return (w.queue_search.visible, w.queue_empty.visible, w.queue_no_matches.visible,
            w.queue_scroller.visible, w.queue_summary.visible)


def test_empty_queue_shows_only_the_empty_state():
    w = _Window([])
    refresh_queue_visibility(w)
    assert _states(w) == (False, True, False, False, False)
    assert w.queue_summary.text is None


def test_populated_queue_without_query_shows_everything_and_never_calls_the_filter():
    w = _Window(["a", "b"])
    refresh_queue_visibility(w)
    assert _states(w) == (True, False, False, True, True)
    assert w.calls == []
    assert w.queue_summary.text == "2 items"


def test_whitespace_only_query_counts_as_no_query():
    w = _Window(["a", "b"], query="   ")
    refresh_queue_visibility(w)
    assert w.calls == [] and w.queue_summary.text == "2 items"


def test_query_filters_with_the_row_predicate_and_reports_the_total():
    w = _Window(["a", "b", "c"], query="x", matches=lambda p: p != "b")
    refresh_queue_visibility(w)
    assert w.calls == ["a", "b", "c"]
    assert _states(w) == (True, False, False, True, True)
    assert w.queue_summary.text == "2 items of 3 in queue"


def test_single_match_uses_the_singular_noun():
    w = _Window(["a", "b"], query="x", matches=lambda p: p == "a")
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "1 item of 2 in queue"


def test_no_matches_shows_the_no_match_state_and_zero_items():
    w = _Window(["a", "b"], query="x", matches=lambda p: False)
    refresh_queue_visibility(w)
    assert _states(w) == (True, False, True, False, True)
    assert w.queue_summary.text == "0 items of 2 in queue"


def test_single_item_without_query_is_singular():
    w = _Window(["a"])
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "1 item"


def test_known_durations_are_summed_into_the_label():
    w = _Window(["a", "b"], durations={"a": 60, "b": 65})
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "2 items · 2:05"


def test_a_missing_duration_marks_the_total_as_a_lower_bound():
    w = _Window(["a", "b"], durations={"a": 60})
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "2 items · 1:00+"


def test_zero_total_adds_no_duration_suffix():
    w = _Window(["a", "b"], durations={"a": 0})
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "2 items"


def test_duration_counts_only_the_visible_rows():
    w = _Window(["a", "b"], query="x", durations={"a": 30, "b": 600},
                matches=lambda p: p == "a")
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "1 item of 2 in queue · 0:30"


@pytest.mark.parametrize("query,expected", [("x", True), (" x ", True), ("", False)])
def test_query_presence_is_judged_after_stripping(query, expected):
    w = _Window(["a"], query=query)
    refresh_queue_visibility(w)
    assert bool(w.calls) is expected


def test_any_positive_total_gets_a_duration_suffix_even_below_one_second():
    w = _Window(["a"], durations={"a": 0.5})
    refresh_queue_visibility(w)
    assert w.queue_summary.text == "1 item · 0:00"
