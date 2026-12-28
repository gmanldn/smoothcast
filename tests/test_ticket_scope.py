"""Scoped ticket marking on a red qualification: pure decision logic, no network."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import promote_test as pt  # noqa: E402
import qualify_baseline as qb  # noqa: E402
import ticket_scope as ts  # noqa: E402

KNOWN = frozenset({"streamer", "queue_core"})
FILES = {"tests/test_streamer.py": "import streamer\nfrom queue_core import x\n",
         "tests/test_bare.py": "import os\n"}
LOG = ("\x1eFix pid probe (#11)\n\x1f\nsrc/streamer.py\ntests/test_streamer.py\n"
       "\x1eDocs (#12)\n\x1f\ndocs/readme.md\n"
       "\x1eLoad fix (#13)\n\x1f\nsrc/queue_core.py\n")


def test_ids_map_to_their_test_module():
    assert ts.test_module("tests.test_streamer.Case::test_a") == "test_streamer"
    assert ts.test_module("tests/test_streamer.py::test_a") == "test_streamer"
    assert ts.test_module("weird::x") is None


def test_failing_test_implicates_itself_and_first_party_imports():
    hit = ts.implicated(["tests.test_streamer::t"], FILES.get, known=KNOWN)
    assert {"tests/test_streamer.py", "src/streamer.py", "src/queue_core.py"} <= hit
    assert "os" not in "".join(hit)


def test_unlocatable_failure_holds_every_ticket():
    hit = ts.implicated(["mystery::t"], FILES.get, known=KNOWN)
    assert hit == {ts.ALL}
    clear, held = ts.split_tickets(ts.parse_log(LOG), pt.covered_tickets, hit)
    assert clear == [] and held == [11, 12, 13]


def test_tickets_outside_the_failing_scope_are_clear():
    hit = ts.implicated(["tests.test_streamer::t"], FILES.get, known=KNOWN)
    clear, held = ts.split_tickets(ts.parse_log(LOG), pt.covered_tickets, hit)
    assert clear == [12] and held == [11, 13]


def test_crash_without_junit_is_soft_but_missing_lane_is_hard():
    jobs = {"Regressions / Regression suite (ubuntu-24.04)": "failure",
            "Regressions / Regression suite (macos-15)": "success",
            "Regressions / Regression suite (windows-2025)": "success"}
    junit = {"Regressions / Regression suite (ubuntu-24.04)": None,
             "Regressions / Regression suite (macos-15)": frozenset(),
             "Regressions / Regression suite (windows-2025)": frozenset()}
    verdict = qb.evaluate(jobs, junit, {})
    assert not verdict.ok and verdict.soft == verdict.reasons
    del jobs["Regressions / Regression suite (macos-15)"]
    assert any("missing" in r for r in qb.evaluate(jobs, junit, {}).reasons if r not in verdict.soft)


def test_scoped_comment_never_claims_promotion():
    text = pt.tested_comment(issue=12, sha="a" * 40, previous="b" * 40, version="2.7.1",
                             run_url="https://x/run/1", scoped="2 new failing test(s) elsewhere keep the snapshot red")
    assert "NOT promoted" in text and "was promoted to `test`" not in text
    assert pt.tested_marker(12, "a" * 40) in text
