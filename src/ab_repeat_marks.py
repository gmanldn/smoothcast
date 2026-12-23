"""GUI-free A-B loop marking shared by the desktop buttons and the web room (#3060).

The desktop mixin and the room command both call these functions on the same
``ab_repeat.ABRepeat`` so the two surfaces mark, reject and describe a loop
identically. No toolkit, no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass

from castctl import fmt_time

OPS = ("mark_a", "mark_b", "clear")


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str


def mark_a(repeat, position: float | None, duration: float) -> Outcome:
    if position is None or not repeat.mark_start(position, duration):
        return Outcome(False, "Move to a valid point before the end, then mark A")
    return Outcome(True, f"A–B loop starts at {fmt_time(position)}")


def mark_b(repeat, position: float | None, duration: float) -> Outcome:
    if position is None or not repeat.mark_end(position, duration):
        return Outcome(False, "Mark B after A and before the end of the file")
    start = repeat.start if repeat.start is not None else 0.0
    return Outcome(True, f"A–B repeat set to {fmt_time(start)}–{fmt_time(position)}")


def clear(repeat) -> Outcome:
    repeat.clear()
    return Outcome(True, "A–B repeat cleared")


def apply(repeat, op: str, position: float | None, duration: float) -> Outcome:
    if op == "mark_a":
        return mark_a(repeat, position, duration)
    if op == "mark_b":
        return mark_b(repeat, position, duration)
    if op == "clear":
        return clear(repeat)
    return Outcome(False, "Unknown A–B loop operation")


def view(repeat) -> dict:
    """Marks and button labels for the room status document."""
    start, end = repeat.start, repeat.end
    return {
        "a": start, "b": end,
        "a_label": "Mark A" if start is None else f"A · {fmt_time(start)}",
        "b_label": "Mark B" if end is None else f"B · {fmt_time(end)}",
    }
