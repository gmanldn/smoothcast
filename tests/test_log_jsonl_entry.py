"""Behaviour guards for the one-line JSON error-log entry (src/log_jsonl.py)."""
from __future__ import annotations

import json

import log_jsonl
from log_jsonl import _clip, entry

STAMP = "2026-01-01T00:00:00Z"


def _parse(line):
    assert "\n" not in line
    return json.loads(line)


def test_plain_message_has_ts_level_msg_only():
    rec = _parse(entry(STAMP, "boom", None, False, 4000))
    assert rec == {"ts": STAMP, "level": "error", "msg": "boom"}
    assert list(rec) == ["ts", "level", "msg"]


def test_output_is_compact_and_keeps_unicode_unescaped():
    line = entry(STAMP, "café", None, False, 4000)
    assert "é" in line and "\\u" not in line
    assert ", " not in line and '": ' not in line


def test_command_id_is_recorded_as_a_string_and_prefix_removed():
    rec = _parse(entry(STAMP, "[command:42] failed", 42, False, 4000))
    assert rec["msg"] == "failed" and rec["command"] == "42"


def test_prefix_for_a_different_command_is_left_in_place():
    rec = _parse(entry(STAMP, "[command:7] failed", 42, False, 4000))
    assert rec["msg"] == "[command:7] failed"


def test_prefix_without_trailing_space_is_not_stripped():
    rec = _parse(entry(STAMP, "[command:42]failed", 42, False, 4000))
    assert rec["msg"] == "[command:42]failed"


def test_prefix_is_not_stripped_when_there_is_no_trace_id():
    rec = _parse(entry(STAMP, "[command:42] failed", None, False, 4000))
    assert rec["msg"] == "[command:42] failed" and "command" not in rec


def test_trace_id_zero_is_still_a_trace_id():
    rec = _parse(entry(STAMP, "[command:0] x", 0, False, 4000))
    assert rec["command"] == "0" and rec["msg"] == "x"


def test_command_id_is_capped_at_64_characters():
    rec = _parse(entry(STAMP, "x", "c" * 100, False, 4000))
    assert rec["command"] == "c" * 64


def test_traceback_is_a_field_only_when_requested_and_non_blank():
    msg = "oops\nTraceback\n  line 1\nValueError: bad\n"
    rec = _parse(entry(STAMP, msg, None, True, 4000))
    assert rec["msg"] == "oops"
    assert rec["traceback"] == "Traceback\n  line 1\nValueError: bad"
    assert "traceback" not in _parse(entry(STAMP, msg, None, False, 4000))
    assert "traceback" not in _parse(entry(STAMP, "oops\n  \n", None, True, 4000))
    assert "traceback" not in _parse(entry(STAMP, "oops", None, True, 4000))


def test_clip_keeps_head_or_tail_and_never_splits_a_character():
    assert _clip("abcdef", 3) == "abc"
    assert _clip("abcdef", 3, tail=True) == "def"
    assert _clip("ab", 10) == "ab"
    assert _clip("éé", 3) == "é"
    assert _clip("éé", 3, tail=True) == "é"


def test_oversized_text_steps_down_and_the_line_fits_the_budget():
    rec = _parse(entry(STAMP, "m" * 20000, None, False, 20000))
    assert len(rec["msg"]) == 7000
    line = entry(STAMP, "m" * 20000, None, False, 3000)
    assert len(line.encode()) <= 3000
    assert len(_parse(line)["msg"]) == 2500
    line = entry(STAMP, "m" * 20000, None, False, 1000)
    assert len(line.encode()) <= 1000 and len(_parse(line)["msg"]) == 800
    line = entry(STAMP, "m" * 20000, None, False, 300)
    assert len(line.encode()) <= 300 and len(_parse(line)["msg"]) == 200


def test_budget_boundary_is_inclusive():
    line = entry(STAMP, "x", None, False, 4000)
    n = len(line.encode())
    assert entry(STAMP, "x", None, False, n) == line
    assert _parse(entry(STAMP, "x", None, False, n - 1))["msg"] == "entry too large to record"


def test_traceback_keeps_its_tail_where_the_cause_is():
    trace = "\n".join(f"frame {i}" for i in range(2000)) + "\nRealError: the cause"
    rec = _parse(entry(STAMP, "head\n" + trace, None, True, 3000))
    assert rec["traceback"].endswith("RealError: the cause")
    assert len(entry(STAMP, "head\n" + trace, None, True, 3000).encode()) <= 3000


def test_impossible_budget_returns_the_fixed_marker_entry():
    rec = _parse(entry(STAMP, "x" * 500, "id", True, 10))
    assert rec == {"ts": STAMP, "level": "error", "msg": "entry too large to record"}


def test_ladder_limits_are_pinned():
    big = "z" * 9000
    assert len(_parse(entry(STAMP, big, None, False, 10**6))["msg"]) == 7000
    assert log_jsonl.json is json
