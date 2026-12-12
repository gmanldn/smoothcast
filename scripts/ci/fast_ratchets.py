#!/usr/bin/env python3
"""Cheap feedback from the existing architectural ratchets, not qualification."""
from pathlib import Path
import runpy
import time

ROOT = Path(__file__).resolve().parents[2]
CHECKS = {
    "test_complexity_budget.py": ("test_repository_stays_within_the_committed_baseline",),
    "test_no_silent_swallow.py": (
        "test_no_new_silent_exception_swallowing_on_playback_paths",
        "test_allow_list_shrinks_with_the_code",
        "test_broad_silent_handlers_across_src_only_shrink"),
    "test_openapi_drift.py": ("test_committed_openapi_matches_the_generated_document",),
    "test_subprocess_timeout_ratchet.py": (
        "test_every_blocking_subprocess_call_in_src_has_a_timeout",),
}


def _describe(exc: BaseException) -> str:
    """Keep diagnostics useful even for exceptions with an empty message."""
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def run(root: Path = ROOT) -> int:
    if not __debug__:
        print("Fast ratchets refused: Python assertions are disabled")
        return 1
    failed = False
    for file, selectors in CHECKS.items():
        path = root / "tests" / file
        load_started = time.monotonic()
        try:
            namespace = runpy.run_path(str(path))
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            elapsed = time.monotonic() - load_started
            failed = True
            detail = f"guard module failed to load ({_describe(exc)})"
            for selector in selectors:
                print(f"FAIL {file}::{selector}: {detail} ({elapsed:.3f}s)")
            continue

        for selector in selectors:
            name = f"{file}::{selector}"
            started = time.monotonic()
            guard = namespace.get(selector)
            if not callable(guard):
                elapsed = time.monotonic() - started
                print(f"FAIL {name}: missing or non-callable guard ({elapsed:.3f}s)")
                failed = True
                continue
            try:
                guard()
            except KeyboardInterrupt:
                raise
            except BaseException as exc:
                elapsed = time.monotonic() - started
                print(f"FAIL {name}: {_describe(exc)} ({elapsed:.3f}s)")
                failed = True
            else:
                print(f"PASS {name} ({time.monotonic() - started:.3f}s)")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(run())
