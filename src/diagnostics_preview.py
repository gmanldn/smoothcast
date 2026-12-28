"""Bounded on-screen preview of the redacted diagnostics bundle (#5145). Writes and sends nothing."""
from __future__ import annotations

import json
from pathlib import Path

import diagnose_bundle

PREVIEW_MAX_CHARS = 20000


def preview_default(root: Path) -> dict:
    """Same content as the saved bundle, cut to ``PREVIEW_MAX_CHARS``; ``truncated`` says the file holds more."""
    data = diagnose_bundle.collect(Path(root), **diagnose_bundle.default_kwargs(root))
    text = json.dumps(data, indent=2, sort_keys=True)
    return {"text": text[:PREVIEW_MAX_CHARS], "truncated": len(text) > PREVIEW_MAX_CHARS}
