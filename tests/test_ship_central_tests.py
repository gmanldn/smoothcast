"""ship leaves test suites to central certification (#5669). Local git only, no network.
# Snapshot repair: the cap tracks fast_gate.MAX_EARLY_WARNING_TESTS (see the develop commits named in the ship message).

Owner direction 2026-12-11: agents do not run expensive tests; tests run centrally
and qualified commits are promoted to ``test``. ship keeps compile, ruff, mypy
and a short list of static guards; everything else it would have run is owed to
the batch certifier and reported UNVERIFIED, never as a pass.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def central_default(monkeypatch):
    monkeypatch.delenv("SC_SHIP_LOCAL_TESTS", raising=False)


@pytest.mark.parametrize("value, expected", [(None, False), ("", False), ("0", False), ("true", False),
                                             ("1", True), (" 1 ", True)])
def test_local_suites_are_strictly_opt_in(value, expected):
    assert agent.ship_local_tests({} if value is None else {"SC_SHIP_LOCAL_TESTS": value}) is expected


def test_static_guards_exist_and_cover_the_drift_that_reddened_develop():
    # One cap, owned by the fast gate the list is read from; a second number here only drifts.
    cap = agent.fast_gate.MAX_EARLY_WARNING_TESTS
    assert len(set(agent.STATIC_GUARDS)) == len(agent.STATIC_GUARDS) <= cap, "keep the list short and cheap"
    for guard in agent.STATIC_GUARDS:
        assert (REPO / guard).is_file(), guard
    for needed in ("test_sync_pyproject.py", "test_installed_artifact_contract.py", "test_openapi_contract.py",
                   "test_raw_threads.py", "test_no_raw_replace.py", "test_no_silent_swallow.py",
                   "test_broad_except_ratchet.py", "test_complexity_budget.py",
                   "test_browser_suite_registry.py", "test_ruff_baselines.py",
                   "test_windows_portability_lint.py", "test_import_cycles.py",
                   "test_module_import_graph.py", "test_sqlite_inventory.py"):
        assert "tests/" + needed in agent.STATIC_GUARDS, needed


def test_central_split_runs_only_guards_and_owes_the_rest(tmp_path):
    (tmp_path / "tests").mkdir()
    present = agent.STATIC_GUARDS[:2]
    for guard in present:
        (tmp_path / guard).write_text("", encoding="utf-8")
    selected = ["tests/test_feature.py", present[0], "tests/test_other.py"]
    guards, central = agent.central_split(selected, local=False, root=tmp_path)
    assert guards == list(present), "every guard that exists runs, selected or not"
    assert central == ["tests/test_feature.py", "tests/test_other.py"]
    assert agent.central_split(selected, local=True, root=tmp_path) == ([], [])
    # A checkout without the guard files (a fixture repository) changes nothing.
    assert agent.central_split(selected, local=False, root=tmp_path / "empty") == ([], selected)
