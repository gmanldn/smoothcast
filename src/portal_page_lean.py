"""The room's page as it is sent: without the comments written for whoever reads its source."""
from __future__ import annotations

import gzip
import re
from functools import lru_cache

SCRIPT = re.compile(rb"(<script\b[^>]*>)(.*?)(</script>)", re.S)
COMMENT = re.compile(rb"^[ \t]*//.*\n", re.M)  # whole lines only: what follows code on its line stays


@lru_cache(maxsize=8)  # guest or host, with a PIN or without, offer or none
def without_comments(page: bytes) -> bytes:
    """``page`` with every line of its scripts that is a comment left out: 30 of 355 KB compressed."""
    return SCRIPT.sub(lambda script: script[1] + COMMENT.sub(b"", script[2]) + script[3], page)


@lru_cache(maxsize=8)
def compressed(page: bytes) -> bytes:
    """Made once per page: the same bytes go to every visitor until the service restarts."""
    return gzip.compress(page, 6, mtime=0)


def accepts_gzip(header: str) -> bool:
    """Whether an ``Accept-Encoding`` value names gzip and does not refuse it (``q=0``)."""
    for choice in header.lower().split(","):
        name, _, weight = choice.replace(" ", "").partition(";q=")
        if name == "gzip":
            return not weight or weight.strip("0.") != ""
    return False


def as_sent(page: bytes, accept: str) -> tuple[bytes, dict[str, str]]:
    """The page for this client, and the headers that say how it is packed (#10797)."""
    lean = without_comments(page)
    if not accepts_gzip(accept):
        return lean, {"Vary": "Accept-Encoding"}
    return compressed(lean), {"Vary": "Accept-Encoding", "Content-Encoding": "gzip"}
