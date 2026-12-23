"""Independent wire oracle for the virtual device lab (#5123).

Judges the (namespace, payload) calls a fake receiver recorded, using only the
scenario's expected control actions. It shares no code with the receiver, so a
receiver bug cannot make its own behaviour look correct. Anything it cannot
parse fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass

CONTROL = frozenset({"LOAD", "PLAY", "PAUSE", "STOP", "SEEK", "LAUNCH", "SET_VOLUME",
                     "QUEUE_LOAD", "EDIT_TRACKS_INFO"})


@dataclass(frozen=True)
class Verdict:
    ok: bool
    observed: tuple[str, ...]
    missing: tuple[str, ...] = ()
    unexpected: tuple[str, ...] = ()
    malformed: int = 0


def judge(calls, *, expected) -> Verdict:
    observed: list[str] = []
    malformed = 0
    for call in calls:
        try:
            _, data = call
            kind = data["type"]
            if not isinstance(kind, str) or not kind:
                raise TypeError
        except (TypeError, ValueError, KeyError):
            malformed += 1
            continue
        if kind in CONTROL:
            observed.append(kind)
    want = list(expected)
    pos = 0
    missing: list[str] = []
    for kind in want:
        try:
            pos = observed.index(kind, pos) + 1
        except ValueError:
            missing.append(kind)
    budget = list(want)
    unexpected: list[str] = []
    for kind in observed:
        if kind in budget:
            budget.remove(kind)
        else:
            unexpected.append(kind)
    ok = not (missing or unexpected or malformed)
    return Verdict(ok, tuple(observed), tuple(missing), tuple(unexpected), malformed)
