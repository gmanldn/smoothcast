"""Per-attempt cast artifacts and redaction (ARCH-10, #698 first slice).

Each cast attempt gets its own folder under ``<root>/attempts/`` holding argv,
the ffmpeg stderr tail, the plan reason, timings and the outcome, so a retry
never overwrites an earlier attempt. Only the newest ``keep`` folders survive and
each file is size-capped. ``redact`` strips media paths and tokens before any
bundle leaves the machine. Stdlib only; never raises into the caller.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import paths

KEEP = 20
MAX_FILE = 64 * 1024

# A header value runs to the end of its line or quote ("Bearer <secret>", "a=1; b=2").
_HEADER = re.compile(
    r"""(?i)\b((?:proxy-)?authorization|(?:set-)?cookie)(\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\r\n"']+)""")
# Keys may carry a prefix (access_token, client_secret); values may be quoted.
_TOKEN = re.compile(
    r"""(?i)\b(\w*(?:token|csrf|secret|password)|pin|authorization|cookie)(=|:)\s*(?:"[^"]*"|'[^']*'|\S+)""")
# URLs carry hosts, media names and query secrets; keep only that one was present (#5145).
# It starts only at the first character of a run, or a long dotted run is slow.
_URL = re.compile(r"""(?i)(?<![a-z0-9+.-])[a-z0-9+.-]+://[^\s"'<>]+""")
_PATH = re.compile(r"(?:(?<=\s)|^|(?<=[=\"']))/(?:[^\s\"':]+/)*[^\s\"':]+")
# Quoted Windows paths may contain spaces and JSON-escaped separators. FFmpeg's filter
# escaping puts backslashes before the drive's colon.
_WIN_QUOTED = re.compile(r"""(["'])(?:[A-Za-z]\\*:[\\/]|\\{2})[^"'\r\n]+\1""")
# A path ends at a space, a quote or a colon, unless the colon belongs to a drive ("a.mkv;D:/b").
_IN_PATH = r"""(?:[^\s"':]|:(?=[\\/]))"""
_WIN = re.compile(rf"\b[A-Za-z]\\*:[\\/]+{_IN_PATH}+")


def redact(text: str) -> str:
    """Remove secrets and filesystem paths (media names can identify people)."""
    text = _HEADER.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", text)
    text = _TOKEN.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", text)
    text = _URL.sub("<url>", text)
    text = _WIN_QUOTED.sub(lambda m: m.group(1) + "<path>" + m.group(1), text)
    # An unquoted path ends at its first space, which may be inside the account's own name.
    for home in sorted({str(paths.home()), str(paths.account_home() or "")}, key=len, reverse=True):
        text = paths.hide_home(text, home, lambda _rest: "<path>", _IN_PATH + "*")
    text = _WIN.sub("<path>", text)
    return _PATH.sub("<path>", text)


def _active_trace_id() -> str | None:
    try:
        import command_trace
        return command_trace.current_id()
    except Exception:  # noqa: BLE001 - tracing must never break an attempt
        return None


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:12]


class Attempt:
    def __init__(self, folder: Path, correlation_id: str):
        self.folder, self.correlation_id = folder, correlation_id
        self._started = time.monotonic()

    def write(self, name: str, content: str | bytes) -> None:
        data = content.encode("utf-8", "replace") if isinstance(content, str) else content
        try:
            (self.folder / name).write_bytes(data[-MAX_FILE:])   # keep the tail: that is the failure
        except OSError:
            pass

    def finish(self, outcome: str, reason: str = "") -> None:
        self.write("outcome.json", json.dumps({
            "correlation_id": self.correlation_id, "outcome": outcome, "reason": reason,
            "seconds": round(time.monotonic() - self._started, 3)}))


def begin(root: Path, *, argv: list[str] | None = None, plan_reason: str = "",
          correlation_id: str | None = None, keep: int = KEEP) -> Attempt:
    """Create a fresh attempt folder and prune old ones."""
    # Default to the active command trace so an attempt folder matches its trace (#698).
    cid = correlation_id or _active_trace_id() or new_correlation_id()
    cid = re.sub(r"[^A-Za-z0-9_-]", "", str(cid))[:32] or new_correlation_id()
    base = Path(root) / "attempts"
    stamp = f"{int(time.time() * 1000):013d}-{cid}"
    folder = base / stamp
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
    except OSError:
        pass
    attempt = Attempt(folder, cid)
    attempt.write("argv.json", json.dumps(argv or []))
    attempt.write("plan.txt", plan_reason)
    _prune(base, keep)
    return attempt


def _prune(base: Path, keep: int) -> None:
    try:
        folders = sorted(p for p in base.iterdir() if p.is_dir())
    except OSError:
        return
    for old in folders[:-keep] if keep > 0 else folders:
        shutil.rmtree(old, ignore_errors=True)


def bundle(root: Path) -> dict[str, dict[str, str]]:
    """Redacted view of the retained attempts, ready to write out on user request."""
    out: dict[str, dict[str, str]] = {}
    base = Path(root) / "attempts"
    try:
        folders = sorted(p for p in base.iterdir() if p.is_dir())
    except OSError:
        return out
    for folder in folders:
        files = {}
        try:
            items = sorted(folder.iterdir())
        except OSError:      # an unreadable folder must not fail the whole bundle
            continue
        for item in items:
            try:
                if item.is_symlink() or not item.is_file():
                    continue     # only our own regular files; never follow a link or block on a FIFO
                with open(item, "rb") as stream:
                    raw = stream.read(MAX_FILE)
                files[item.name] = redact(raw.decode("utf-8", errors="replace"))
            except OSError:
                continue
        out[folder.name] = files
    return out
