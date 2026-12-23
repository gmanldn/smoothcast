"""Node slices of the update control need the page helper it calls (#6169).

The control's IIFE calls ``updateRolloverState`` on its failure paths, but the page
defines that helper outside the IIFE. A slice that cuts only the IIFE must carry the
page's own definition, not a stub that could drift from it.
"""
from __future__ import annotations


def with_rollover(js: str, block: str) -> str:
    start = js.index("function updateRolloverState(")
    end = js.index("\n}\n", start) + len("\n}\n")
    return js[start:end] + block
