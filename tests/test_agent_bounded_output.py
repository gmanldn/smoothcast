"""#856 bounded tool/test output: concise success, bounded failure, private log.

Pure unit tests over the summary helpers plus one real subprocess timeout and a
missing-tool case. No GUI, network, Chromecast or personal checkout is touched.
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

FAIL_ID = "tests/test_x.py::test_broken"


def test_long_success_is_concise():
    report = agent.summarize_output("line\n" * 100000, "", 0, label="pytest (1 files)")
    assert "exit 0" in report
    assert "failing:" not in report
    assert len(report.encode("utf-8")) < 400


def test_failure_keeps_ids_and_bounds_output(tmp_path):
    out = "FAILED " + FAIL_ID + "\n" + ("noise line\n" * 50000)
    log = agent.private_log_path("check-pytest", out, git_dir=tmp_path)
    report = agent.summarize_output(out, "stderr tail\n", 1,
                                    label="pytest (1 files)", log_path=log)
    assert "exit 1" in report
    assert FAIL_ID in report
    assert "bytes omitted" in report
    assert str(log) in report
    assert len(report.encode("utf-8")) < 6000
    assert log.read_text(encoding="utf-8") == out  # full diagnostic retained


def test_short_failure_shows_all_output():
    out = "Traceback (most recent call last):\nValueError: nope\n"
    report = agent.summarize_output(out, "", 1, label="check")
    assert "ValueError: nope" in report
    assert "omitted" not in report


def test_exit_status_and_failing_identifiers_are_preserved():
    out = "FAILED tests/test_a.py::test_x\nFAILED tests/test_b.py::test_y\n"
    before = agent.failing_ids(out)
    for code in (1, 2, 5, 7):
        report = agent.summarize_output(out, "", code, label="check")
        assert f"exit {code}" in report
        assert all(ident in report for ident in before)


def test_unicode_output_survives_truncation():
    out = ("é" * 5000) + "FAILED " + FAIL_ID + "\n" + ("λ" * 5000)
    report = agent.summarize_output(out, "", 1, label="check")
    report.encode("utf-8")  # must remain valid UTF-8
    assert "\ufffd" not in report
    assert len(report.encode("utf-8")) < 6000


def test_secrets_redacted_in_report_but_kept_in_log(tmp_path):
    secret = "token=ghp_" + "a" * 36
    out = f"FAILED {FAIL_ID}\n{secret}\n"
    log = agent.private_log_path("check-secret", out, git_dir=tmp_path)
    report = agent.summarize_output(out, "", 1, label="check", log_path=log)
    assert "ghp_aaaa" not in report
    assert "[redacted" in report
    assert "ghp_aaaa" in log.read_text(encoding="utf-8")


def test_duplicate_output_reuses_one_log(tmp_path):
    content = "same output\n"
    first = agent.private_log_path("check", content, git_dir=tmp_path)
    second = agent.private_log_path("check", content, git_dir=tmp_path)
    assert first == second
    assert len(list((tmp_path / agent.LOG_DIR).iterdir())) == 1


def test_private_log_fails_closed_when_unwritable(tmp_path):
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")
    assert agent.private_log_path("check", "data", git_dir=blocker) is None


def test_timeout_is_reported_not_raised(tmp_path, monkeypatch):
    # A private permit pool: this tests the time budget, not whether the shared host
    # pool happens to be free (it went budget-wait whenever a batch held the slots).
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    res, reason = agent.run_headless_check(
        [sys.executable, "-c", "import time; time.sleep(5)"], timeout=1)
    assert res is None
    assert "time budget" in reason


def test_missing_tool_is_reported_not_raised():
    res, reason = agent.run_headless_check(["smoothcast-does-not-exist-856"])
    assert res is None
    assert "unavailable" in reason
