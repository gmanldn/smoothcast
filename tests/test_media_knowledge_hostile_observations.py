"""One unreadable stored observation must not hide the readable ones."""
import media_knowledge
import pytest

KEY = "film:tt0000001"
GOOD = '{"duration": 600}'
BAD = ["not json", "{" * 1500]


@pytest.fixture
def store(tmp_path):
    return media_knowledge.MediaKnowledge(tmp_path / "knowledge.db")


@pytest.mark.parametrize("bad", BAD, ids=["text", "unclosed"])
def test_bad_row_does_not_hide_good_row(store, bad):
    assert store.record_observation(KEY, GOOD)
    assert store.record_observation(KEY, bad)
    assert store.observations(KEY) == [{"duration": 600}]


def test_non_object_row_is_skipped_and_good_rows_kept(store):
    assert store.record_observation(KEY, "[1, 2]")
    assert store.record_observation(KEY, GOOD)
    assert store.observations(KEY) == [{"duration": 600}]


def test_bad_row_before_good_row(store):
    assert store.record_observation(KEY, "not json")
    assert store.record_observation(KEY, GOOD)
    assert store.observations(KEY) == [{"duration": 600}]
