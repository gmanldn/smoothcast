"""JUnit cost profiling requires no product imports or test re-execution."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import junit_profile as jp  # noqa: E402


def test_rank_and_aggregate_cases(tmp_path):
    path = tmp_path / "report.xml"
    path.write_text("""<testsuites><testsuite>
        <testcase classname="tests.test_a.Class" time="2.5"><failure>SECRET</failure></testcase>
        <testcase classname="tests.test_b" time="5"/>
        <testcase classname="tests.test_a" time="4"><skipped/></testcase>
        </testsuite></testsuites>""")
    rows = jp.profile(path)
    assert rows == [("test_a", 6.5, 2, 1, 1), ("test_b", 5.0, 1, 0, 0)]
    summary = jp.render(rows, 1)
    assert "11.5 aggregate case-seconds" in summary
    assert "56.5%" in summary
    assert "test_b" not in summary and "SECRET" not in summary


@pytest.mark.parametrize("xml", [
    "<testsuite/>", "<wrong/>", "<testsuite>",
    "<!DOCTYPE x><testsuite/>",
    '<testsuite><testcase time="nan"/></testsuite>',
    '<testsuite><testcase time="-1"/></testsuite>',
])
def test_invalid_report_not_green(tmp_path, xml):
    path = tmp_path / "report.xml"
    path.write_text(xml)
    assert jp.main([str(path)]) == 1


def test_missing_and_unattributed(tmp_path):
    path = tmp_path / "report.xml"
    assert jp.main([str(path)]) == 1
    path.write_text('<testsuite><testcase classname="unsafe|name" time="0"/></testsuite>')
    assert jp.profile(path) == [("unattributed", 0.0, 1, 0, 0)]
    assert "0.0%" in jp.render(jp.profile(path))
