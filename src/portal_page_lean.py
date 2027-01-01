"""The room's page as it is sent: without the comments written for whoever reads its source."""
from __future__ import annotations

import re
from functools import lru_cache

SCRIPT = re.compile(rb"(<script\b[^>]*>)(.*?)(</script>)", re.S)
COMMENT = re.compile(rb"^[ \t]*//.*\n", re.M)  # whole lines only: what follows code on its line stays


@lru_cache(maxsize=8)  # guest or host, with a PIN or without, offer or none
def without_comments(page: bytes) -> bytes:
    """``page`` with every line of its scripts that is a comment left out: 30 of 355 KB compressed."""
    return SCRIPT.sub(lambda script: script[1] + COMMENT.sub(b"", script[2]) + script[3], page)
