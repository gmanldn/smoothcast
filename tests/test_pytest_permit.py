"""The per-host pytest permit plugin (#3271): opt-outs, weight, and real acquire/release."""
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import pytest_permit as plugin  # noqa: E402
import process_budget  # noqa: E402


def test_skip_reasons():
    assert plugin.skip_reason({}) is None
    assert "CI" in plugin.skip_reason({"CI": "true"})
    assert "CI" in plugin.skip_reason({"GITHUB_ACTIONS": "true"})
    assert "opted out" in plugin.skip_reason({plugin.OPT_OUT: "0"})
    assert "already holds" in plugin.skip_reason({plugin.HELD: "1"})
    assert plugin.skip_reason({plugin.HELD: "0"}) is None
    assert "worker" in plugin.skip_reason({}, worker=True)


@pytest.mark.parametrize("n,slots,expected", [(None, 4, 1), (0, 4, 1), (3, 4, 3),
                                              (8, 2, 2), ("auto", 4, 1), (99, 99, 8)])
def test_weight_follows_worker_count_capped_to_capacity(n, slots, expected):
    assert plugin.weight_for(n, slots) == expected


def test_wait_seconds_rejects_bad_values():
    assert plugin.wait_seconds({plugin.WAIT: "5"}) == 5
    for bad in ("x", "nan", "-1", "inf"):
        assert plugin.wait_seconds({plugin.WAIT: bad}) == plugin.DEFAULT_WAIT


def session(**option):
    return SimpleNamespace(config=SimpleNamespace(option=SimpleNamespace(**option)))


def test_session_takes_and_releases_a_real_permit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.delenv(plugin.OPT_OUT, raising=False)
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)  # may run under CI
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 2)
    plugin._STATE.clear()
    plugin.pytest_sessionstart(session(numprocesses=2))
    assert "waiting for test permit" in capsys.readouterr().err
    assert plugin._STATE["permit"] is not None
    import os
    assert os.environ[plugin.HELD] == "1"
    with pytest.raises(process_budget.BudgetWaitExceeded):  # both slots are taken
        process_budget.acquire(2, 0.2, weight=1)
    plugin.pytest_sessionfinish(None)
    assert plugin.HELD not in os.environ
    process_budget.acquire(2, 0.2, weight=2).release()


def test_held_by_parent_does_not_double_count(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.setenv(plugin.HELD, "1")
    plugin._STATE.clear()
    plugin.pytest_sessionstart(session(numprocesses=4))
    assert "permit" not in plugin._STATE


def test_worker_and_opt_out_never_acquire(monkeypatch):
    monkeypatch.delenv(plugin.HELD, raising=False)
    plugin._STATE.clear()
    worker = session(numprocesses=2)
    worker.config.workerinput = {}
    plugin.pytest_sessionstart(worker)
    monkeypatch.setenv(plugin.OPT_OUT, "0")
    plugin.pytest_sessionstart(session(numprocesses=2))
    assert "permit" not in plugin._STATE


def test_starved_pool_aborts_loudly_not_silently(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.delenv(plugin.OPT_OUT, raising=False)
    monkeypatch.setenv(plugin.WAIT, "0.2")
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 1)
    plugin._STATE.clear()
    with process_budget.acquire(1, 1):
        with pytest.raises(pytest.exit.Exception) as caught:
            plugin.pytest_sessionstart(session(numprocesses=1))
    assert "UNVERIFIED" in str(caught.value) and caught.value.returncode == 3


def test_root_conftest_registers_the_plugin_statically():
    text = (Path(__file__).resolve().parents[1] / "conftest.py").read_text("utf-8")
    assert 'pytest_plugins = ["pytest_permit"]' in text


def test_workers_are_reduced_to_the_granted_weight_and_env_is_restored(tmp_path, monkeypatch, capsys):
    import os
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 1)
    plugin._STATE.clear()
    sess = session(numprocesses=4)
    plugin.pytest_sessionstart(sess)  # must not wait for weight 4 on a 1-slot pool
    assert sess.config.option.numprocesses == 1
    assert "reduced 4 -> 1" in capsys.readouterr().err
    plugin.pytest_sessionfinish(None)
    assert plugin.HELD not in os.environ


def test_previous_held_value_is_restored(tmp_path, monkeypatch):
    import os
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 2)
    plugin._STATE.clear()
    monkeypatch.setenv(plugin.HELD, "0")
    plugin.pytest_sessionstart(session(numprocesses=1))
    assert os.environ[plugin.HELD] == "1"
    plugin.pytest_sessionfinish(None)
    assert os.environ[plugin.HELD] == "0"
