"""Detach JSON-shaped status trees without the generic deepcopy walk (#5611)."""
from __future__ import annotations

from copy import deepcopy

_ATOMS = frozenset({str, int, float, bool, type(None)})


def _clone(value):
    kind = type(value)
    if kind in _ATOMS:
        return value
    if kind is dict:
        return {key: _clone(item) for key, item in value.items()}
    if kind is list:
        return [_clone(item) for item in value]
    return deepcopy(value)  # tuples, sets, subclasses and custom objects keep full semantics


def detach(state):
    """Independent copy of a status tree; JSON-shaped trees skip the generic deepcopy walk."""
    try:
        return _clone(state)
    except RecursionError:  # a cyclic tree: deepcopy's memo handles it
        return deepcopy(state)
