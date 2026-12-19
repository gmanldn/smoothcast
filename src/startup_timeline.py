"""Startup timeline: where the first second goes (issue #463).

Marks are first-write-wins, in milliseconds since this module was first
imported (the first line of the GUI entry module, so it excludes ~30 ms of
interpreter boot). ``interactive`` is the first idle main-loop iteration after
the first GTK paint completes. Stdlib only; safe to call from any thread.

Being that first import also makes this the one place that runs before every
application module is compiled, so the managed-generation bytecode policy is
pinned here (#1883).
"""
from __future__ import annotations

import threading
import time

import managed_bytecode
import paths

BUDGET_MS = 800.0
# Phases persisted as ``startup.<mark>`` histograms next to ``app.startup`` so a
# slow cold start is attributable after the process exits (#2373). ``main`` is
# the GUI entry after module imports; the rest are GTK activation milestones.
PHASES = ("main", "window_built", "activate", "presented", "first_frame")
_T0 = time.monotonic()
_marks: dict[str, float] = {}
_lock = threading.Lock()

# A process running from ``releases/<commit>`` must not keep the ``__pycache__``
# its own imports write into that tree: a launcher older than that tolerance
# reads those files as a dirty source, refuses the generation and boots the flat
# install instead, so the app keeps opening a stale build while a newer one sits
# staged and unused. Running here — before any application module is compiled —
# keeps the generation exactly as the updater staged it. A source checkout or a
# flat install has no release root and is untouched (#1883).
managed_bytecode.install(__file__, paths.cache_dir())


def mark(name: str) -> None:
    """Record ``name`` once; later calls for the same name are ignored."""
    with _lock:
        _marks.setdefault(name, (time.monotonic() - _T0) * 1000.0)


def mark_idle() -> bool:
    """GLib idle callback: the main loop is idle after the first paint."""
    mark("interactive")
    marks = snapshot()["marks_ms"]
    ms = marks.get("interactive")
    if ms is not None:
        import latency_stats
        stats = latency_stats.shared()
        stats.record("app.startup", ms)   # saved at shutdown (#698)
        for phase in PHASES:              # a mark never reached stays missing, not zero
            if phase in marks:
                stats.record("startup." + phase, marks[phase])
    return False


def snapshot() -> dict:
    """Marks in order, plus the interactive time against the budget (None until reached)."""
    with _lock:
        marks = {name: round(ms, 1) for name, ms in sorted(_marks.items(), key=lambda kv: kv[1])}
    interactive = marks.get("interactive")
    return {"marks_ms": marks, "budget_ms": BUDGET_MS,
            "within_budget": None if interactive is None else interactive <= BUDGET_MS}


def reset() -> None:
    """Forget all marks and restart the clock (tests only)."""
    global _T0
    with _lock:
        _marks.clear()
        _T0 = time.monotonic()
