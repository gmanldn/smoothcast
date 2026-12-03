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
