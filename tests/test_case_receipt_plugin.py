"""The hosted regression lane writes a per-case receipt through an opt-in plugin (#7458)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "scripts" / "ci" / "receipt_plugin"
WORKFLOW = (ROOT / ".github" / "workflows" / "develop-regressions.yml").read_text(encoding="utf-8")


def _run(tmp_path, *, receipt, extra=(), source="def test_ok(): assert True\n"):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "SMOOTHCAST_"))}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONPATH"] = str(PLUGIN_DIR)
    import site
    if site.ENABLE_USER_SITE and site.USER_BASE:  # conftest isolates HOME, hiding a user-site pytest
        env.setdefault("PYTHONUSERBASE", site.USER_BASE)
    if receipt is not None:
        env["SMOOTHCAST_CASE_RECEIPT"] = str(receipt)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_x.py").write_text(source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-c", str(tmp_path / "pytest.ini"), "-p", "case_receipt_plugin",
         "--basetemp", str(tmp_path / "bt"), str(tmp_path / "test_x.py"), *extra],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)


def test_plugin_writes_the_per_case_receipt_when_asked(tmp_path):
    receipt = tmp_path / "receipt.json"
    run = _run(tmp_path, receipt=receipt)
    assert run.returncode == 0, run.stdout + run.stderr
    data = json.loads(receipt.read_text("utf-8"))
    assert list(data["case_receipt"]["phases"]) == ["test_x.py::test_ok"]


def test_plugin_is_inert_without_the_variable(tmp_path):
    run = _run(tmp_path, receipt=None)
    assert run.returncode == 0, run.stdout + run.stderr
    assert not list(tmp_path.glob("*.json"))


def test_workflow_wires_the_receipt_on_the_linux_leg_only():
    assert "coverage_args+=(-p case_receipt_plugin)" in WORKFLOW
    linux = WORKFLOW.index('if [ "${{ matrix.os }}" = ubuntu-24.04 ]')
    assert linux < WORKFLOW.index("coverage_args+=(-p case_receipt_plugin)") < WORKFLOW.index("python -m pytest -q tests")
    assert "regression-case-receipt.sha256" in WORKFLOW
    assert "regression-case-receipt.json" in WORKFLOW.split("Preserve per-platform test evidence", 1)[1]


def test_explicit_receipt_option_records_skips_but_grants_no_positive_file(tmp_path):
    receipt = tmp_path / "ship.json"
    run = _run(tmp_path, receipt=None, extra=("--sc-positive-receipt", str(receipt)),
               source="import pytest\ndef test_ok(): assert True\n"
                      "@pytest.mark.skip(reason='not exercised')\ndef test_skip(): pass\n")
    assert run.returncode == 0, run.stdout + run.stderr
    data = json.loads(receipt.read_text("utf-8"))
    assert data["passed"] == {}
    assert data["case_receipt"]["phases"]["test_x.py::test_skip"] == [
        ["setup", "skipped"], ["teardown", "passed"]]
