"""The rival parity matrix stays complete, evidence-backed and rendered (#9324)."""
from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("render_parity", REPO / "scripts/ci/render_parity.py")
parity = importlib.util.module_from_spec(_SPEC)
sys.modules["render_parity"] = parity
_SPEC.loader.exec_module(parity)

EXPECTED = {
    "Playback": 19, "Library": 14, "People": 4, "Screens": 8, "House": 4, "Reach": 5, "Install": 3,
}


@pytest.fixture(scope="module")
def doc():
    return parity.load()


def _row(doc, feature):
    return next(row for _group, row in parity.rows(doc) if row["feature"] == feature)


def test_every_group_and_row_the_ticket_lists_is_present(doc):
    assert {group["name"]: len(group["rows"]) for group in doc["groups"]} == EXPECTED
    for _group, row in parity.rows(doc):
        assert set(row) == {"feature", "vlc", "jellyfin", "plex", "smoothcast"}, row["feature"]


def test_the_checked_in_matrix_has_no_evidence_or_tracking_gaps(doc):
    assert parity.problems(doc) == []


def test_the_page_is_current_and_states_its_date(doc):
    page = parity.PAGE.read_text(encoding="utf-8")
    assert page == parity.render(doc)
    assert f"As of {doc['date']}." in page
    assert parity.main(["--check"]) == 0


def test_a_rival_no_agent_can_read_is_marked_for_a_person(doc):
    page = parity.render({**doc, "needs_person": {"plex": "its pages are closed"}})
    assert "Every Plex answer marked † needs a person to check it: its pages are closed." in page
    assert "needs a person" not in parity.render({**doc, "needs_person": {}})
    assert "plex" in doc["needs_person"]


def test_summary_counts_add_up_to_the_row_count(doc):
    info = parity.summary(doc)
    assert info["rows"] == sum(EXPECTED.values())
    for name, counts in info["counts"].items():
        assert sum(counts.values()) == info["rows"], name
    assert 0 < info["rival_cells_checked"] <= info["rival_cells"]


def test_a_yes_without_a_test_is_refused(doc):
    broken = copy.deepcopy(doc)
    _row(broken, "Bookmarks")["smoothcast"] = {"status": "yes"}
    assert any("Bookmarks" in line and "evidence" in line for line in parity.problems(broken))


def test_a_yes_naming_a_missing_file_or_test_is_refused(doc):
    broken = copy.deepcopy(doc)
    _row(broken, "Bookmarks")["smoothcast"]["evidence"] = "tests/test_no_such_file.py::test_x"
    _row(broken, "Chapters")["smoothcast"]["evidence"] = "tests/test_parity_matrix.py::test_no_such_test"
    found = parity.problems(broken)
    assert any("does not exist" in line for line in found)
    assert any("has no test named test_no_such_test" in line for line in found)


def test_a_yes_naming_a_skipped_test_or_a_file_outside_tests_is_refused(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_s.py").write_text(
        "import pytest\n\n@pytest.mark.skip(reason='later')\ndef test_a():\n    assert True\n\n"
        "@pytest.mark.skipif(False, reason='needs a browser')\ndef test_b():\n    assert True\n",
        encoding="utf-8")
    (tmp_path / "other.py").write_text("def test_c():\n    assert True\n", encoding="utf-8")
    assert "is skipped" in parity.evidence_problem("tests/test_s.py::test_a", tmp_path)
    assert parity.evidence_problem("tests/test_s.py::test_b", tmp_path) is None
    assert "not under tests/" in parity.evidence_problem("other.py::test_c", tmp_path)
    assert "not under tests/" in parity.evidence_problem("tests/../other.py::test_c", tmp_path)


@pytest.mark.parametrize("status", ["partial", "module-only", "no"])
def test_anything_short_of_yes_needs_a_tracking_issue(doc, status):
    broken = copy.deepcopy(doc)
    _row(broken, "Bookmarks")["smoothcast"] = {"status": status}
    assert any("Bookmarks" in line and "tracking issue" in line for line in parity.problems(broken))
    _row(broken, "Bookmarks")["smoothcast"]["issue"] = 1
    assert not any("Bookmarks" in line for line in parity.problems(broken))


def test_rival_cells_need_a_known_status_and_a_source_about_that_rival(doc):
    broken = copy.deepcopy(doc)
    _row(broken, "Bookmarks")["vlc"] = {"status": "maybe", "source": "recalled"}
    _row(broken, "Chapters")["plex"] = {"status": "yes", "source": "vlc_features"}
    _row(broken, "Search")["jellyfin"] = {"status": "yes", "source": "nowhere"}
    found = parity.problems(broken)
    assert any("Bookmarks: vlc status" in line for line in found)
    assert any("Chapters: plex cites a page about vlc" in line for line in found)
    assert any("Search: jellyfin names no known source" in line for line in found)


def test_unchecked_rival_answers_are_marked_as_such_on_the_page(doc):
    page = parity.render(doc)
    info = parity.summary(doc)
    unchecked = info["rival_cells"] - info["rival_cells_checked"]
    assert f"† ({unchecked} of {info['rival_cells']})" in page
    assert page.count(" †") >= unchecked
