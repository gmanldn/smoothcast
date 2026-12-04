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

Micro lane (#3472): a serial run naming 1-3 test files (``tests/test_x.py[::node]``, nothing
else) takes a ``process_budget`` micro permit instead, so a two-second focused run no longer
queues behind a batch. Its process tree is held to ``process_budget.MICRO_MIB``: above it the
run is killed with exit 3 and an UNVERIFIED message (rerun with ``SMOOTHCAST_PYTEST_LANE=heavy``),
never a pass. A busy micro pool tries one free heavy slot without waiting again.
"""
from __future__ import annotations

import math
import os
import re
import signal
import sys
import threading
import time

import pytest

import process_budget
import temp_base

temp_base.activate()  # test temp on the root disk, not the RAM tmpfs (inherited by every child)

HELD = "SMOOTHCAST_PERMIT_HELD"
OPT_OUT = "SMOOTHCAST_PYTEST_PERMIT"
WAIT = "SMOOTHCAST_PYTEST_PERMIT_WAIT"
LANE = "SMOOTHCAST_PYTEST_LANE"
DEFAULT_WAIT = 900.0
_STATE: dict = {}
_TEST_FILE_ARG = re.compile(r"^[^\s:]+\.py(::\S+)?$")


def micro_selection(args, numprocesses, environ=os.environ) -> bool:
    """A serial run whose every positional argument is one of at most three test files."""
    if environ.get(LANE, "").strip() == "heavy" or numprocesses not in (None, 0):
        return False
    if environ.get("SMOOTHCAST_BROWSER_SMOKE", "").strip() not in ("", "0"):  # Chromium: heavy
        return False
    args = list(args or [])
    if not args or not all(_TEST_FILE_ARG.match(str(a)) for a in args):
        return False
    return len({str(a).split("::")[0] for a in args}) <= process_budget.MICRO_TEST_FILES


def _breach(cap_mib: int, exit=os._exit) -> None:
    capman = _STATE.get("capman")
    if capman is not None:  # the message must reach the terminal, not a capture buffer
        try:
            capman.suspend_global_capture(in_=True)
        except Exception:  # noqa: BLE001 - exiting regardless; never mask the stop
            pass
    print(f"\nUNVERIFIED: this test run exceeded the {cap_mib} MiB micro test permit and was stopped; "
          f"rerun with {LANE}=heavy", file=sys.stderr, flush=True)
    me = os.getpid()
    for pid in _descendants(me):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    exit(3)


def _descendants(root: int) -> list[int]:
    parent = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as handle:
                    parent[int(name)] = int(handle.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
    found, grew = {root}, True
    while grew:
        before = len(found)
        found |= {pid for pid, ppid in parent.items() if ppid in found}
        grew = len(found) != before
    return sorted(found - {root})


def _watch(cap_mib: int, stop: threading.Event, exit=os._exit) -> None:
    while not stop.is_set():
        if process_budget._tree_rss_mib(os.getpid()) > cap_mib:
            _breach(cap_mib, exit)
            return
        time.sleep(process_budget.MICRO_SAMPLE_SECONDS)


def _acquire(config, slots: int, weight: int, wait: float):
    """(permit, lane). Micro for small serial runs when the host has micro capacity."""
    if weight == 1 and micro_selection(getattr(config, "args", None),
                                       getattr(config.option, "numprocesses", None)):
        try:
            permit = process_budget.acquire_micro_session(wait)
        except process_budget.BudgetWaitExceeded:
            return process_budget.acquire(slots, 0, weight=weight), "heavy"
        if permit is not None:
            return permit, "micro"
    return process_budget.acquire(slots, wait, weight=weight), "heavy"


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
        permit, lane = _acquire(config, slots, weight, wait_seconds())
    except process_budget.BudgetWaitExceeded as exc:
        pytest.exit(f"UNVERIFIED: no test permit within {wait_seconds():g}s ({exc})", returncode=3)
    _STATE["permit"] = permit
    if lane == "micro":
        manager = getattr(config, "pluginmanager", None)
        _STATE["capman"] = manager.getplugin("capturemanager") if manager is not None else None
        _STATE["stop"] = stop = threading.Event()
        threading.Thread(target=_watch, args=(process_budget.MICRO_MIB, stop), daemon=True).start()
    _STATE["previous"] = os.environ.get(HELD)
    os.environ[HELD] = "1"  # nested pytest, pytester and xdist workers must not re-queue
    if type(requested) is int and requested > weight:
        config.option.numprocesses = weight  # never run more workers than the permit covers
        print(f"test permit: xdist workers reduced {requested} -> {weight} (host capacity)",
              file=sys.stderr, flush=True)


def pytest_sessionfinish(session) -> None:
    _STATE.pop("capman", None)
    stop = _STATE.pop("stop", None)
    if stop is not None:
        stop.set()
    permit = _STATE.pop("permit", None)
    if permit is not None:
        previous = _STATE.pop("previous", None)
        if previous is None:
            os.environ.pop(HELD, None)
        else:
            os.environ[HELD] = previous
        permit.release()
