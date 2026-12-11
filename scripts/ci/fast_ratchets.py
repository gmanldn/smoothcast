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
}


def run(root: Path = ROOT) -> int:
    if not __debug__:
        print("Fast ratchets refused: Python assertions are disabled")
        return 1
    failed = False
    for file, selectors in CHECKS.items():
        try:
            namespace = runpy.run_path(str(root / "tests" / file))
        except Exception as exc:  # report import/read failures, never pass them
            print(f"FAIL {file}: {type(exc).__name__}: {exc}")
            failed = True
            continue
        for selector in selectors:
            started = time.monotonic()
            name = f"{file}::{selector}"
            try:
                namespace[selector]()
            except Exception as exc:  # retain feedback from other independent guards
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
                failed = True
            else:
                print(f"PASS {name} ({time.monotonic() - started:.3f}s)")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(run())
