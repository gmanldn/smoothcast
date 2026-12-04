"""GUI-free live casting console shared by the native Info tab and the web page (#3059).

``shared().add(text)`` records one redacted, bounded line. Identical consecutive
lines coalesce into one row with a repeat count, so a retry storm cannot flood
the log or the browser. Lines never keep file paths, URLs, addresses or long
token-like strings: this feed is read by the host browser, never by guests.
Nothing here imports GTK or touches the network.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

MAX_LINES = 200          # retained, same bound as the native console
VISIBLE_LINES = 60       # what any reader is shown
MAX_TEXT = 200

_QUOTED_PATH = re.compile(r"""(['"])[^'"\n]*[\\/][^'"\n]*\1""")
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://\S+")
# An unquoted path may contain spaces, so a path swallows the rest of the line.
_WIN_PATH = re.compile(r"(?<![\w])(?:[A-Za-z]:[\\/]|\\\\).*$")
_POSIX_PATH = re.compile(r"(?<![\w.])(?:~|\.\.?)?/[^\s/].*$")
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_SECRET_PAIR = re.compile(r"(?i)\b(token|secret|password|passwd|key|pin|csrf|auth\w*)(\s*[=:]\s*)\S+")
_LONG_TOKEN = re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{24,}\b")


def redact(text: object) -> str:
    """One plain, printable, path-free line (or ``""``)."""
    value = "".join(ch if ch.isprintable() else " " for ch in str(text))
    value = " ".join(value.split())
    value = _SECRET_PAIR.sub(lambda m: m.group(1) + m.group(2) + "[hidden]", value)
    value = _QUOTED_PATH.sub("[path]", value)
    value = _URL.sub("[link]", value)
    value = _WIN_PATH.sub("[path]", value)
    value = _POSIX_PATH.sub("[path]", value)
    value = _IPV4.sub("[address]", value)
    value = _LONG_TOKEN.sub("[hidden]", value)
    return value[:MAX_TEXT]


def format_line(entry: dict) -> str:
    """The native console's ``[HH:MM:SS] text`` form (with a repeat suffix)."""
    stamp = time.strftime("%H:%M:%S", time.localtime(float(entry.get("at") or 0)))
    count = int(entry.get("count") or 1)
    return f"[{stamp}] {entry.get('text', '')}" + (f" (x{count})" if count > 1 else "")


class ConsoleLog:
    def __init__(self, clock=time.time, limit: int = MAX_LINES) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._lines: deque[dict] = deque(maxlen=limit)
        self._seq = 0

    def add(self, text: object) -> None:
        clean = redact(text)
        if not clean:
            return
        with self._lock:
            self._seq += 1
            last = self._lines[-1] if self._lines else None
            if last is not None and last["text"] == clean:
                last.update(count=last["count"] + 1, at=self._clock(), seq=self._seq)
                return
            self._lines.append({"seq": self._seq, "at": self._clock(), "text": clean, "count": 1})

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
            self._seq += 1  # readers holding an old cursor still see the change

    def snapshot(self, since: int = 0, limit: int = VISIBLE_LINES) -> dict:
        """Newest ``limit`` lines changed after ``since``, oldest first, plus the cursor."""
        with self._lock:
            rows = [dict(line) for line in self._lines if line["seq"] > since]
            return {"revision": self._seq, "lines": rows[-max(1, min(limit, VISIBLE_LINES)):]}


_SHARED = ConsoleLog()


def shared() -> ConsoleLog:
    return _SHARED
