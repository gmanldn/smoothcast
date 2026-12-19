"""The page's accent table as a JSON string literal, computed once per distinct input set.

``design_tokens.web_accents`` runs a contrast search (about 18 ms) that depends only on the
reviewed presets and colour schemes, so a page load reuses the last result while those
inputs are unchanged and recomputes as soon as either changes.
"""
from __future__ import annotations

import json

import accent
import design_tokens

_memo: tuple[object, str] | None = None


def literal() -> str:
    """``json.dumps(json.dumps(web_accents()))``: the string the page embeds as __SC_ACCENTS__."""
    global _memo
    key = (accent.PRESETS, json.dumps(design_tokens.SCHEMES, sort_keys=True))
    memo = _memo
    if memo is not None and memo[0] == key:
        return memo[1]
    value = json.dumps(json.dumps(design_tokens.web_accents(), separators=(",", ":")))
    _memo = (key, value)
    return value
