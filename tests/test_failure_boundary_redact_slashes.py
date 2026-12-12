"""Redacting an exception message must stay fast on a hostile run of separators (#694).

``failure_boundary.redact`` runs inside the last-resort failure boundary, on
``str(exc)``. Its path patterns let one segment class match the separator too,
so a message such as a long run of ``/`` backtracked exponentially and hung the
very code meant to report a failure.
"""
import time

import failure_boundary


def _seconds(text):
    started = time.perf_counter()
    result = failure_boundary.redact(text)
    return result, time.perf_counter() - started


def test_posix_separator_flood_is_redacted_promptly():
    _, took = _seconds("/" * 36)
    assert took < 1.0  # exponential backtracking exceeds this by orders of magnitude


def test_windows_separator_flood_is_redacted_promptly():
    _, took = _seconds("C:" + "\\" * 36)
    assert took < 1.0


def test_ordinary_paths_still_collapse_to_the_final_name():
    out = failure_boundary.redact("open /srv/media//c.mkv failed; C:\\Users\\x\\d.srt too")
    assert ".../c.mkv" in out and ".../d.srt" in out
    assert "/srv" not in out and "Users" not in out
