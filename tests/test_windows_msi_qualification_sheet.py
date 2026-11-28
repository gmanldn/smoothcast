import pathlib
import re

SHEET = (pathlib.Path(__file__).resolve().parents[1] / "docs" / "windows-msi-qualification.md").read_text(encoding="utf-8")


def test_nine_steps_and_no_unevidenced_pass():
    rows = re.findall(r"^\| (\d) \|.*\| (PASS|FAIL|BLOCKED) \| (.*) \|$", SHEET, re.M)
    assert [r[0] for r in rows] == [str(i) for i in range(1, 10)]
    for _n, result, evidence in rows:
        if result != "BLOCKED":
            assert evidence.strip() not in ("", "none"), "PASS/FAIL needs evidence"
