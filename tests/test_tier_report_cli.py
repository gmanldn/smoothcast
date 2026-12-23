"""Tier reporting never repeats collection unless separate wall budgets require it."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import tier_report as report  # noqa: E402
from process_budget import Result  # noqa: E402


def test_combined_report_runs_once(monkeypatch, capsys):
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return Result("ok", 0, "unit 3 tests\ncontract 2 tests\n5 passed\n")

    monkeypatch.setattr(report, "run_bounded", run)
    assert report.main(["--tiers", "unit,contract,unit", "--", "tests/test_demo.py"]) == 0
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[cmd.index("-m", 2) + 1] == "unit or contract"
    assert "-n" not in cmd and cmd[-1] == "tests/test_demo.py"
    assert kwargs["timeout"] == 600 and kwargs["wait"] == 30
    assert "unit 3 tests" in capsys.readouterr().out


def test_wall_budgets_keep_independent_measurements(monkeypatch):
    calls = []

    def run(group, extra, workers, timeout):
        calls.append(group)
        return Result("ok", 0, "2 passed"), 2.0

    monkeypatch.setattr(report, "run_tiers", run)
    assert report.main(["--tiers", "unit,contract", "--budget", "unit=1"]) == 1
    assert calls == [["unit"], ["contract"]]


@pytest.mark.parametrize("status,code", [("failed", 1), ("failed", 5),
                                         ("timeout", None), ("budget-wait", None)])
def test_unverified_and_failed_runs_are_not_green(monkeypatch, status, code):
    monkeypatch.setattr(report, "run_tiers", lambda *a: (Result(status, code, ""), 0.1))
    assert report.main(["--tiers", "unit,contract"]) == 1


@pytest.mark.parametrize("args", [["--tiers", "unknown"], ["--tiers", "unit,"],
                                  ["--budget", "unit=nan"], ["--budget", "contract=1"],
                                  ["--timeout", "inf"], ["--workers", "40"]])
def test_invalid_input_fails_before_launch(monkeypatch, args):
    monkeypatch.setattr(report, "run_bounded", lambda *a, **k: pytest.fail("launched"))
    with pytest.raises(SystemExit) as exc:
        report.main(args)
    assert exc.value.code == 2


@pytest.mark.parametrize("workers", [0, 1, 2])
def test_reserves_parent_and_workers(monkeypatch, workers):
    calls = []
    monkeypatch.setattr(report, "run_bounded",
                        lambda cmd, **kw: calls.append(kw) or Result("ok", 0, "1 passed"))
    assert report.main(["--workers", str(workers)]) == 0
    assert calls[0]["weight"] == workers + 1


@pytest.mark.parametrize("extra", [["-n", "auto"], ["--numprocesses=40"], ["--tx", "popen"]])
def test_refuses_unbudgeted_parallelism(extra):
    with pytest.raises(SystemExit) as exc:
        report.main(["--", *extra])
    assert exc.value.code == 2
