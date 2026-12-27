"""The vision status page covers every promise and only claims what a test proves (#9433)."""
from __future__ import annotations

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import render_vision_status as vision


def _promises() -> list[tuple[str, str]]:
    """(section, first line) of every pillar bullet and day-in-the-life step."""
    found, section, day = [], None, False
    for line in (ROOT / "docs" / "VISION.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            day, section = line == "## A day in the life", None
        elif line.startswith("### ") and re.match(r"### [1-8]\. ", line):
            section = line[4:]
        elif section and line.startswith("- "):
            found.append((section, line[2:]))
        elif day and re.match(r"\*\*\d\d:\d\d\.\*\*", line):
            found.append(("A day in the life", line[2:]))
    return found


def test_every_pillar_item_and_day_step_has_a_row():
    rows, promises = vision.load()["rows"], _promises()
    assert len({section for section, _ in promises}) == 9
    missing = [(section, line) for section, line in promises
               if not any(r["section"] == section and line.startswith(r["quote"]) for r in rows)]
    assert not missing


def test_data_is_valid_and_the_page_is_current():
    assert vision.problems(vision.load()) == []
    assert vision.PAGE.read_text(encoding="utf-8") == vision.render(vision.load())


def test_delivered_rows_refuse_missing_or_skipped_tests(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "import pytest\n\n@pytest.mark.skip\ndef test_off():\n    pass\n", encoding="utf-8")
    for evidence in ("tests/test_x.py::test_off", "tests/test_x.py::test_gone", None):
        row = {"item": "x", "status": "delivered", "evidence": evidence}
        assert vision.problems({"rows": [row]}, tmp_path), evidence


def test_page_states_its_date_and_commit():
    doc = vision.load()
    assert f"As of {doc['date']}, develop at `{doc['commit']}`" in vision.PAGE.read_text(encoding="utf-8")
