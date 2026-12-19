"""Resolve the merge conflicts that need no judgement, so the coordinator need not ask for a rebase.

Pure functions over three blob texts (base, ours = develop, theirs = ticket). A path is resolved only
when the result is provable: identical edits, JSON objects whose changed keys are disjoint, and
``pyproject.toml`` lists that both sides only extended. Anything else returns None and stays a conflict
for the owner. Stdlib only; the merged text is re-parsed before it is accepted.
"""
from __future__ import annotations

import difflib
import json
import re

_LIST_ITEM = re.compile(r'^\s*"[^"\n]+",?\s*$')
_TEXT_ADDITIVE = {"pyproject.toml"}
_ABSENT = object()


def resolve(path, base, ours, theirs):
    """The merged text, or None when the three versions need a human."""
    if ours is None or theirs is None:
        return None
    if ours == theirs:
        return ours
    if base is None:
        return None
    if path.endswith(".json"):
        return _json(base, ours, theirs)
    if path in _TEXT_ADDITIVE:
        return _additive(path, base, ours, theirs)
    return None


def _merge_value(base, ours, theirs):
    if ours == theirs:
        return ours
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    if isinstance(base, dict) and isinstance(ours, dict) and isinstance(theirs, dict):
        merged = {}
        for key in dict.fromkeys([*ours, *theirs]):
            value = _merge_value(base.get(key, _ABSENT), ours.get(key, _ABSENT), theirs.get(key, _ABSENT))
            if value is _CONFLICT:
                return _CONFLICT
            if value is not _ABSENT:
                merged[key] = value
        return merged
    return _CONFLICT


_CONFLICT = object()


def _layout(text):
    """The dump settings that reproduce *text* exactly, or None when its layout is not one we know."""
    data = json.loads(text)
    for indent in (2, 4, None):
        for sort_keys in (False, True):
            for ensure_ascii in (True, False):
                dumped = json.dumps(data, indent=indent, sort_keys=sort_keys, ensure_ascii=ensure_ascii)
                if dumped + ("\n" if text.endswith("\n") else "") == text:
                    return indent, sort_keys, ensure_ascii
    return None


def _json(base, ours, theirs):
    try:
        b, o, t = json.loads(base), json.loads(ours), json.loads(theirs)
        layout = _layout(ours)
    except ValueError:
        return None
    if layout is None:
        return None
    merged = _merge_value(b, o, t)
    if merged is _CONFLICT or merged is _ABSENT:
        return None
    indent, sort_keys, ensure_ascii = layout
    text = json.dumps(merged, indent=indent, sort_keys=sort_keys, ensure_ascii=ensure_ascii)
    return text + ("\n" if ours.endswith("\n") else "")


def _insertions(base_lines, side_lines):
    """{base index: inserted lines} when *side* only inserted lines, else None."""
    out = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, base_lines, side_lines, autojunk=False).get_opcodes():
        if tag == "insert":
            out[i1] = side_lines[j1:j2]
        elif tag != "equal":
            return None
    return out


def _additive(path, base, ours, theirs):
    b, o, t = (x.splitlines(keepends=True) for x in (base, ours, theirs))
    mine, other = _insertions(b, o), _insertions(b, t)
    if mine is None or other is None:
        return None
    out = []
    for index in range(len(b) + 1):
        a, c = mine.get(index, []), other.get(index, [])
        if a and c and a != c:
            if not all(_LIST_ITEM.match(line) for line in a + c):
                return None
            c = [line for line in c if line not in a]
            merged = sorted([*a, *c], key=lambda s: s.strip().rstrip(","))
            a, c = merged, []
        out.extend(a or c)
        if index < len(b):
            out.append(b[index])
    text = "".join(out)
    try:
        import tomllib  # Python 3.11+; without it the TOML proof is unavailable, so do not resolve
    except ModuleNotFoundError:
        return None
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    return text
