"""Opt-in pytest plugin: write the per-case receipt of a hosted run (#7458).

Activate with ``-p case_receipt_plugin`` and ``SMOOTHCAST_CASE_RECEIPT=<path>``
(PYTHONPATH naming this directory). Without the variable it does nothing, and
xdist workers never write, only the controller, so the file is one whole receipt.
The workflow's pytest command stays otherwise unchanged.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

_LAUNCHER = Path(__file__).resolve().parents[1] / "batch_pytest_receipt.py"


def pytest_addoption(parser):
    parser.addoption("--sc-positive-receipt", default="", help="Private positive-case receipt path")


def pytest_configure(config):
    target = (config.getoption("--sc-positive-receipt")
              or os.environ.get("SMOOTHCAST_CASE_RECEIPT", "")).strip()
    if not target or hasattr(config, "workerinput"):
        return
    spec = importlib.util.spec_from_file_location("_batch_pytest_receipt", _LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config.pluginmanager.register(module.PositiveReceipt(Path(target)), "smoothcast-case-receipt")
