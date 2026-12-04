"""Pytest plugin: every pytest run takes a host-wide process permit (#3271, #2566).

About thirty pytest processes from many sessions used to run without a permit, starving
the budgeted ones. The controller process now reserves ``weight`` slots from
``process_budget`` (weight = the xdist worker count, at least 1) for the whole session
and releases them at the end. xdist workers never acquire (they are covered by the
controller's weight).

* ``SMOOTHCAST_PERMIT_HELD`` set (by ``process_budget.run_bounded``/ship/batch_certify):
  a parent already holds the permit, so nothing is acquired (no double counting).
* ``SMOOTHCAST_PYTEST_PERMIT=0``: opt out. ``CI``/``GITHUB_ACTIONS`` set: skipped (single tenant).
* ``SMOOTHCAST_PYTEST_PERMIT_WAIT``: seconds to wait (default 900). Timing out aborts the
  run with an explicit UNVERIFIED message; it is never a pass or a silent skip.
While held, ``SMOOTHCAST_PERMIT_HELD=1`` is exported so nested pytest runs do not wait on us.
"""
from __future__ import annotations

import math
import os
import sys

import pytest

import process_budget

HELD = "SMOOTHCAST_PERMIT_HELD"
OPT_OUT = "SMOOTHCAST_PYTEST_PERMIT"
WAIT = "SMOOTHCAST_PYTEST_PERMIT_WAIT"
DEFAULT_WAIT = 900.0
_STATE: dict = {}


def skip_reason(environ=os.environ, *, worker: bool = False) -> str | None:
    if worker:
        return "xdist worker (the controller holds the permit)"
    if environ.get("CI") or environ.get("GITHUB_ACTIONS"):
        return "CI runner (single tenant)"
    if environ.get(OPT_OUT, "").strip() == "0":
        return f"opted out via {OPT_OUT}=0"
    if environ.get(HELD, "").strip() not in ("", "0"):
        return f"a parent already holds a permit ({HELD})"
    return None


def weight_for(numprocesses, slots: int) -> int:
    """Permit weight: the worker count, 1 for serial/auto-unresolved runs, capped to capacity."""
    count = numprocesses if type(numprocesses) is int else 1
    return max(1, min(count, slots, process_budget.MAX_SLOTS))


def wait_seconds(environ=os.environ) -> float:
    try:
        value = float(environ.get(WAIT, DEFAULT_WAIT))
    except ValueError:
        return DEFAULT_WAIT
    return value if math.isfinite(value) and value >= 0 else DEFAULT_WAIT


def pytest_sessionstart(session) -> None:
    config = session.config
    if skip_reason(worker=hasattr(config, "workerinput")) is not None:
        return
    slots = process_budget.default_slots()
    requested = getattr(config.option, "numprocesses", None)
    weight = weight_for(requested, slots)
    print(f"waiting for test permit (weight {weight} of {slots} host slots; "
          f"opt out: {OPT_OUT}=0)", file=sys.stderr, flush=True)
    try:
        permit = process_budget.acquire(slots, wait_seconds(), weight=weight)
    except process_budget.BudgetWaitExceeded as exc:
        pytest.exit(f"UNVERIFIED: no test permit within {wait_seconds():g}s ({exc})", returncode=3)
    _STATE["permit"] = permit
    _STATE["previous"] = os.environ.get(HELD)
    os.environ[HELD] = "1"  # nested pytest, pytester and xdist workers must not re-queue
    if type(requested) is int and requested > weight:
        config.option.numprocesses = weight  # never run more workers than the permit covers
        print(f"test permit: xdist workers reduced {requested} -> {weight} (host capacity)",
              file=sys.stderr, flush=True)


def pytest_sessionfinish(session) -> None:
    permit = _STATE.pop("permit", None)
    if permit is not None:
        previous = _STATE.pop("previous", None)
        if previous is None:
            os.environ.pop(HELD, None)
        else:
            os.environ[HELD] = previous
        permit.release()
