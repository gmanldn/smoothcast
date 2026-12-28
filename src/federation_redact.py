"""Scrub federation secrets from any text bound for logs, telemetry or crash reports.

Pure and inert. Covers the rule in docs/FEDERATED_ROOMS.md that a room PIN and
private keys never reach diagnostics, logs, URLs or remote peers. Callers pass
every federation-adjacent diagnostic string through ``redact`` first.
"""
from __future__ import annotations

import re

MASK = "********"

# ``pin=12345678`` (query or fragment) keeps its key; a bare 8-digit run is masked.
_PIN_PARAM = re.compile(r"(?i)(\bpin\s*[=:]\s*)\d{8}(?!\d)")
_BARE_PIN = re.compile(r"(?<!\d)\d{8}(?!\d)")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)


def redact(text: object) -> str:
    """Return ``text`` with PINs and private key blocks masked."""
    out = text if isinstance(text, str) else str(text)
    out = _PRIVATE_KEY.sub(MASK, out)
    out = _PIN_PARAM.sub(lambda m: m.group(1) + MASK, out)
    return _BARE_PIN.sub(MASK, out)
