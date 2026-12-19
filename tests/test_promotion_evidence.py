"""A fix receipt is built only from the candidate run's own passing JUnit (#6861)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_evidence as pe
import promotion_recovery_policy as policy

BLOCKED, CAND = "a" * 40, "b" * 40
RUN_OLD, RUN_NEW = "https://x/runs/1", "https://x/runs/2"


def _junit(root: Path, directory: str, cases: dict) -> None:
    d = root / directory
    d.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f'<testcase classname="t" name="{name}">{"" if state == "ok" else f"<{state}/>"}</testcase>'
        for name, state in cases.items())
    (d / "junit.xml").write_text(f"<testsuite>{body}</testsuite>", encoding="utf-8")


def _blocker(ids=("t::a",), kind="test_failure"):
    return {"sha": BLOCKED, "run_url": RUN_OLD,
            "failure": {"kind": kind, "lane": "browser", "test_ids": list(ids)}, "diagnostics": []}


def _refusal(blocker, receipt):
    return policy.refusal(blocker, CAND, "fix", CAND, lambda a, b: True, receipt)


def test_all_failing_ids_proved_green_admits_the_candidate(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok", "b": "ok"})
    receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path))
    assert receipt and receipt.passing_ids == {"t::a", "t::b"}
    assert _refusal(_blocker(), receipt) is None


def test_a_still_failing_or_skipped_id_is_not_proof(tmp_path):
    for state in ("failure", "error", "skipped"):
        d = tmp_path / state
        _junit(d, "browser-piece-1-" + CAND, {"a": state, "b": "ok"})
        receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(d))
        assert "t::a" not in (receipt.passing_ids if receipt else ())
        assert _refusal(_blocker(), receipt)


def test_other_lanes_and_the_blocked_run_itself_are_not_evidence(tmp_path):
    _junit(tmp_path, "regressions-" + CAND, {"a": "ok"})
    assert pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path)) is None
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok"})
    assert pe.build_receipt(_blocker(), CAND, RUN_OLD, str(tmp_path)) is None


def test_non_test_failures_and_missing_evidence_get_no_receipt(tmp_path):
    assert pe.build_receipt(_blocker(kind="timeout"), CAND, RUN_NEW, str(tmp_path)) is None
    assert pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path / "absent")) is None


def test_empty_failure_identity_is_still_refused_by_policy(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok"})
    receipt = pe.build_receipt(_blocker(ids=()), CAND, RUN_NEW, str(tmp_path))
    assert "owner approval" in _refusal(_blocker(ids=()), receipt)


def test_blocker_without_lane_or_sha_gets_no_receipt_instead_of_raising(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok"})
    no_lane = _blocker()
    del no_lane["failure"]["lane"]
    assert pe.build_receipt(no_lane, CAND, RUN_NEW, str(tmp_path)) is None
    no_sha = _blocker()
    del no_sha["sha"]
    assert pe.build_receipt(no_sha, CAND, RUN_NEW, str(tmp_path)) is None


def test_id_failing_in_any_same_lane_report_is_not_proved(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok", "b": "ok"})
    _junit(tmp_path, "browser-piece-2-" + CAND, {"a": "failure"})
    receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path))
    assert receipt.passing_ids == {"t::b"}
    assert _refusal(_blocker(), receipt)


def test_skipped_duplicate_cannot_be_masked_by_passing_occurrence(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok", "b": "ok"})
    _junit(tmp_path, "browser-piece-2-" + CAND, {"a": "skipped"})
    receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path))
    assert receipt and receipt.passing_ids == {"t::b"}
    assert _refusal(_blocker(), receipt)


def test_unreadable_same_lane_report_invalidates_receipt(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok"})
    bad = tmp_path / ("browser-piece-2-" + CAND)
    bad.mkdir()
    (bad / "broken.xml").write_text("<testsuite>")
    assert pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path)) is None


def test_unrelated_bad_lane_does_not_erase_valid_browser_receipt(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok"})
    bad = tmp_path / ("verify-" + CAND)
    bad.mkdir()
    (bad / "broken.xml").write_text("<testsuite>")
    receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path))
    assert receipt and _refusal(_blocker(), receipt) is None


def test_failure_in_another_lane_or_run_is_not_covered_by_a_browser_receipt(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok", "b": "ok"})
    receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path))
    for extra in ({"kind": "test_failure", "lane": "regressions", "test_ids": ["t::b"],
                   "run_url": RUN_OLD},
                  {"kind": "test_failure", "lane": "browser", "test_ids": ["t::b"],
                   "run_url": "https://x/runs/0"},
                  {"kind": "timeout", "lane": "browser", "run_url": RUN_OLD}):
        blocker = _blocker()
        blocker["diagnostics"] = [extra]
        assert "additional failure" in _refusal(blocker, receipt)


def test_same_lane_diagnostic_failures_must_also_be_proved_green(tmp_path):
    _junit(tmp_path, "browser-piece-1-" + CAND, {"a": "ok", "b": "ok"})
    receipt = pe.build_receipt(_blocker(), CAND, RUN_NEW, str(tmp_path))
    blocker = _blocker()
    blocker["diagnostics"] = [{"kind": "test_failure", "lane": "browser",
                               "test_ids": ["t::b"], "run_url": RUN_OLD}]
    assert _refusal(blocker, receipt) is None
    blocker["diagnostics"][0]["test_ids"] = ["t::missing"]
    assert "not proved green" in _refusal(blocker, receipt)
