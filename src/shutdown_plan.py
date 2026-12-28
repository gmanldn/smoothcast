"""Ordered, bounded application shutdown with a clean-exit ledger (issue #465).

``ShutdownPlan`` runs named steps in order, each with a deadline, inside a total
budget (1 s). Steps that do not touch GTK may run on a worker thread so a hung
one is abandoned (and logged by name) instead of freezing the exit; GTK steps run
inline and are only timed. ``ShutdownLedger`` persists whether the previous run
ended cleanly so the next start can count unclean exits. GTK-free, stdlib only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import threading
import time
from typing import Callable, TypeVar

import paths
import task_runtime

T = TypeVar("T")
BUDGET = 1.0           # seconds for the whole shutdown
STEP_DEADLINE = 0.25   # default per step
MAX_STEPS = 64
# Every step name an exit uses. Developer telemetry counts slow steps by these
# names only, so a new step must be added here to be attributed.
STEPS = frozenset({
    "ui_timers", "metrics", "background_work", "join_slate", "sc_core", "portal",
    "house_services", "supervisor", "receiver_watch", "media", "settings", "activity",
    # the windowless daemon's teardown after the ordered plan
    "receiver_stop", "mpris", "portals", "receiver_detach", "core",
})


class ShutdownPlan:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic, budget: float = BUDGET,
                 log: Callable[[str], None] | None = None) -> None:
        self._clock, self.budget, self._log = clock, budget, log or (lambda _msg: None)
        self._started = clock()
        self._steps: list[dict] = []
        self._names: set[str] = set()
        self._lock = threading.Lock()

    def run(self, name: str, fn: Callable[[], object], *, deadline: float = STEP_DEADLINE,
            threaded: bool = False) -> bool:
        """Run one step once; True when it finished inside its deadline."""
        with self._lock:
            if name in self._names or len(self._steps) >= MAX_STEPS:
                return True
            self._names.add(name)
        begin, error = self._clock(), None
        finished = True
        if threaded:
            outcome: dict = {}

            def target(_scope: task_runtime.Scope) -> None:
                try:
                    fn()
                except Exception as exc:        # a failing step must never block the exit  # noqa: BLE001 - a failing step must never block the exit
                    outcome["error"] = type(exc).__name__
            runtime = task_runtime.shared()
            scope = runtime.scope()
            # A timeout bounds the caller's wait, not whether admitted cleanup
            # gets to start. A delayed worker must survive scope cancellation.
            worker = runtime.spawn_daemon(
                f"shutdown-{name}", scope, target,
                thread_name=f"smoothcast-shutdown-{name}", run_after_cancel=True)
            if worker is None:
                error = "RuntimeClosed"
            else:
                worker.join(deadline)
                finished = not worker.is_alive()
            scope.cancel()
            error = outcome.get("error", error)
        else:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - a failing step must never block the exit
                error = type(exc).__name__
        return self._record(name, self._clock() - begin, deadline, finished, error)

    def measure(self, name: str, fn: Callable[[], T], *, deadline: float = STEP_DEADLINE) -> T:
        """Time a teardown stage that keeps its own ordering and error handling.

        Unlike ``run`` the stage runs inline, its result is returned and an
        exception still propagates; the plan only records how long it took, so
        a slow exit names the stage instead of reporting "slow steps: none".
        """
        with self._lock:
            known = name in self._names or len(self._steps) >= MAX_STEPS
            self._names.add(name)
        if known:
            return fn()
        begin = self._clock()
        try:
            return fn()
        finally:
            failure = sys.exc_info()[1]  # still propagating: recorded by type, never handled here
            self._record(name, self._clock() - begin, deadline, True,
                         type(failure).__name__ if failure is not None else None)

    def _record(self, name: str, elapsed: float, deadline: float, finished: bool,
                error: str | None) -> bool:
        overran = elapsed > deadline or not finished
        record = {"name": name, "ms": round(min(elapsed, deadline * 4) * 1000, 1) if not finished
                  else round(elapsed * 1000, 1), "overran": overran, "abandoned": not finished,
                  "error": error}
        with self._lock:
            self._steps.append(record)
        if overran:
            self._log(f"Shutdown step '{name}' took {record['ms']:.0f} ms "
                      f"(limit {deadline * 1000:.0f} ms)" + (" and was abandoned" if not finished else ""))
        if error:
            self._log(f"Shutdown step '{name}' failed: {error}")
        return not overran and error is None

    @property
    def elapsed(self) -> float:
        return self._clock() - self._started

    def report(self) -> dict:
        with self._lock:
            steps = list(self._steps)
        total = self.elapsed * 1000
        return {"total_ms": round(total, 1), "budget_ms": self.budget * 1000,
                "within_budget": total <= self.budget * 1000,
                "overruns": [s["name"] for s in steps if s["overran"]],
                "longest": max(steps, key=lambda s: s["ms"])["name"] if steps else "",
                "steps": steps}


def default_path() -> Path:
    return paths.state_dir() / "shutdown.json"


def _legacy_default_path() -> Path:
    return paths.legacy_cache_dir() / "shutdown.json"


class ShutdownLedger:
    """Counts clean and unclean previous exits; survives crashes by design."""

    def __init__(self, path: Path | None = None, *, clock: Callable[[], float] = time.time) -> None:
        use_default = path is None
        self.path, self._clock = Path(path) if path is not None else default_path(), clock
        self._legacy_path = _legacy_default_path() if use_default else None

    def _store(self):
        import store             # light stdlib module; kept off the startup import path
        return store.Store(self.path, 1)

    def _read(self) -> dict:
        primary = self._store()
        if primary.path.is_file():
            return primary.read()
        legacy_path = self._legacy_path
        if legacy_path is None or not legacy_path.is_file():
            return primary.read()
        import store
        data = store.Store(legacy_path, 1).read()
        # Keep the original as a backup. If the destination write fails, this
        # run can still use its last known shutdown state and retry migration.
        primary.write(data)
        return data

    def _write(self, data: dict) -> None:
        self._store().write(data)   # atomic; a ledger problem must never affect the app

    @staticmethod
    def _count(value: object) -> int:
        return value if isinstance(value, int) and 0 <= value < 10 ** 9 else 0

    def begin(self) -> str:
        """Call once at startup: classify the previous run and mark this one running."""
        data = self._read()
        state = data.get("state")
        previous = "clean" if state == "clean" else ("unclean" if state == "running" else "none")
        clean, unclean = self._count(data.get("clean")), self._count(data.get("unclean"))
        if previous == "clean":
            clean += 1
        elif previous == "unclean":
            unclean += 1
        self._write({"state": "running", "clean": clean, "unclean": unclean,
                     "last_ms": data.get("last_ms"), "last_overruns": data.get("last_overruns", []),
                     "started": int(self._clock())})
        return previous

    def end(self, report: dict) -> None:
        """Call when shutdown has finished: the next start will see a clean exit."""
        data = self._read()
        self._write({"state": "clean", "clean": self._count(data.get("clean")),
                     "unclean": self._count(data.get("unclean")),
                     "last_ms": report.get("total_ms"), "last_overruns": report.get("overruns", [])[:8],
                     "ended": int(self._clock())})

    def summary(self) -> dict:
        """Return classified exits and their unclean fraction (0–1), or None before any exits."""
        data = self._read()
        clean = self._count(data.get("clean"))
        unclean = self._count(data.get("unclean"))
        total = clean + unclean
        return {"clean_exits": clean,
                "unclean_exits": unclean,
                "unclean_exit_ratio": round(unclean / total, 4) if total else None,
                "last_shutdown_ms": data.get("last_ms"),
                "last_overruns": data.get("last_overruns", [])}


def begin_ledger() -> str:
    """Startup hook: classify the previous exit; never raises."""
    try:
        return ShutdownLedger().begin()
    except Exception:  # noqa: BLE001 - startup hook never raises
        return "none"
