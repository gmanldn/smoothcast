"""PR gate scheduling: most relevant tests first, memory-aware pool (#2314). No subprocesses."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def test_tests_run_in_priority_order_direct_then_ratchets_then_importers():
    tests = {"tests/test_widget.py": "", "tests/test_other.py": "import widget\n",
             "tests/test_complexity_budget.py": "", "tests/test_zzz.py": "from widget import x\n",
             "tests/test_unrelated.py": "import os\n"}
    got = agent.tests_for(["src/widget.py"], tests)
    assert got[0] == "tests/test_widget.py"
    assert got.index("tests/test_complexity_budget.py") < got.index("tests/test_other.py")
    assert set(got[-2:]) == {"tests/test_other.py", "tests/test_zzz.py"}
    assert "tests/test_unrelated.py" not in got


def test_pool_shrinks_with_memory_but_never_below_one():
    assert agent.pytest_workers(40, available_mib=64) == 1
    assert agent.pytest_workers(40, available_mib=1300) == 2
    assert agent.pytest_workers(40, available_mib=64000) == agent.PYTEST_BATCH_CAP
    assert agent.pytest_workers(2, available_mib=64000) == 2
    assert agent.pytest_workers(0, available_mib=64000) == 1


def test_shipping_checks_use_shared_budget(monkeypatch):
    calls = []
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setattr(agent, "polite", lambda cmd: cmd)

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return agent.process_budget.Result("failed", 1, "FAILED tests/test_a.py::test_x")

    monkeypatch.setattr(agent.process_budget, "run_micro", run)  # micro lane, heavy fallback inside
    cmd = [sys.executable, "-m", "pytest", "-q", "tests/test_a.py"]
    result, reason = agent._run_once(cmd, 40)
    assert result.returncode == 1 and "FAILED" in result.stdout and reason == ""
    assert calls == [(cmd, {"cwd": agent.ROOT, "wait": 10.0, "timeout": 30.0})]


def test_budget_contention_is_unverified(monkeypatch):
    monkeypatch.setattr(agent.process_budget, "run_bounded",
                        lambda *a, **kw: agent.process_budget.Result("budget-wait", None, "busy"))
    result, reason = agent._run_once([sys.executable, "-c", "pass"], 4)
    assert result is None and "shared process budget unavailable" in reason


def test_direct_xdist_cannot_escape_budget(monkeypatch):
    monkeypatch.setattr(agent.process_budget, "run_bounded",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("launched")))
    result, reason = agent._run_once([sys.executable, "-m", "pytest", "-n", "auto"], 30)
    assert result is None and "parallelism" in reason


def test_inherited_pytest_options_cannot_escape_budget(monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-n auto")
    result, reason = agent._run_once([sys.executable, "-m", "pytest", "-q"], 30)
    assert result is None and "PYTEST_ADDOPTS" in reason


def test_every_static_ratchet_is_scheduled_before_importers_for_a_src_change():
    ratchets = {name: "" for name in agent.RATCHETS}
    assert {"tests/test_broad_except_ratchet.py", "tests/test_request_path_file_openers_ratchet.py",
            "tests/test_settings_key_literals.py"} <= set(ratchets)
    for name in ratchets:
        assert (Path(__file__).resolve().parent / Path(name).name).is_file(), name
    tests = {**ratchets, "tests/test_widget.py": "", "tests/test_other.py": "import widget\n"}
    got = agent.tests_for(["src/widget.py"], tests)
    assert got[0] == "tests/test_widget.py" and got[-1] == "tests/test_other.py"
    assert set(got[1:-1]) == set(ratchets)
    assert not set(ratchets) & set(agent.tests_for(["tests/test_widget.py"], tests))
