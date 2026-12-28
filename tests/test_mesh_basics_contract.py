"""The mesh basics page is honest and in step with its data file (#9315)."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import render_mesh_basics as basics


def test_real_contract_is_valid_and_the_page_is_current():
    doc = basics.load()
    assert basics.problems(doc) == []
    page = basics.PAGE.read_text(encoding="utf-8")
    assert page == basics.render(doc)
    assert len(page.splitlines()) < 120


def _doc(status, tests):
    rows = [{"id": str(n), "name": "n", "promise": "p", "budget": "b", "budget_source": "s",
             "gap": "g", "status": "unproven", "tests": []} for n in range(basics.PROMISES)]
    rows[0].update(status=status, tests=tests)
    return {"promises": rows}


@pytest.mark.parametrize("source, reason", [
    ("def test_other():\n    pass\n", "has no test named"),
    ("import pytest\n@pytest.mark.skip\ndef test_x():\n    pass\n", "is skipped"),
    ("import pytest\n@pytest.mark.skipif(True, reason='r')\ndef test_x():\n    pass\n", "is skipped"),
    ("import pytest\ndef test_x():\n    pytest.skip('later')\n", "is skipped"),
    ("from gate import SKIP_UNLESS_PERF\npytestmark = [SKIP_UNLESS_PERF]\ndef test_x():\n    pass\n", "skipped as a module"),
    ("import pytest\npytestmark = pytest.mark.skip\ndef test_x():\n    pass\n", "skipped as a module"),
    ("import pytest\npytest.importorskip('nope')\ndef test_x():\n    pass\n", "skipped as a module"),
])
def test_a_proven_promise_cannot_rest_on_a_missing_or_skipped_test(tmp_path, source, reason):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_fake.py").write_text(source, encoding="utf-8")
    found = basics.problems(_doc("proven", ["tests/test_fake.py::test_x"]), tmp_path)
    assert len(found) == 1 and reason in found[0]


def test_missing_file_and_a_proven_promise_without_a_test_are_refused(tmp_path):
    (tmp_path / "tests").mkdir()
    missing = basics.problems(_doc("proven", ["tests/test_gone.py::test_x"]), tmp_path)
    assert missing == ["0: tests/test_gone.py does not exist"]
    assert basics.problems(_doc("proven", []), tmp_path) == ["0: a proven promise must name a test"]
