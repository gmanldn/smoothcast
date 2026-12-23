"""Per-command phase timing for ``agent.py ship``/``finish`` (#2343).

Appends one JSON line per command to a bounded local ring
(``<git common dir>/sc-ship-telemetry.jsonl``). Only phase names, durations,
counts, exit code, and a scrubbed refusal tail are stored: absolute paths are
replaced and anything credential-shaped is dropped. Recording never raises and
never changes a lifecycle result. ``SMOOTHCAST_NO_TELEMETRY=1`` disables it.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

RING_NAME = "sc-ship-telemetry.jsonl"
RING_MAX = 2000
TRACKED = ("ship", "finish")
_PATH = re.compile(r"(?:[A-Za-z]:\\|/)[\w.\-~/\\]{3,}")
_SECRET = re.compile(r"(gh[pousr]_\w+|github_pat_\w+|token[=:]\S+|Bearer\s+\S+)", re.I)


def scrub(text: str, limit: int = 160) -> str:
    text = _SECRET.sub("<redacted>", text)
    return _PATH.sub("<path>", text).strip()[:limit]


def ring_path(cwd: Path | None = None) -> Path | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=cwd,
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode or not out.stdout.strip():
        return None
    base = Path(out.stdout.strip())
    return (base if base.is_absolute() else Path(cwd or ".") / base).resolve() / RING_NAME


def append(record: dict, path: Path, limit: int = RING_MAX) -> None:
    """Append and trim to the newest *limit* lines (best effort)."""
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        if path.stat().st_size > limit * 400:
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(lines) > limit:
                tmp = path.with_suffix(".tmp")
                tmp.write_text("\n".join(lines[-limit:]) + "\n", encoding="utf-8")
                os.replace(tmp, path)
    except OSError:
        pass


class _Tee:
    def __init__(self, inner: Any):
        self.inner, self.tail = inner, []

    def write(self, data: str) -> int:
        for line in data.splitlines():
            if line.strip():
                self.tail = (self.tail + [line])[-3:]
        return self.inner.write(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class Recorder:
    def __init__(self) -> None:
        self.phases: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self.exit_code: int | None = None

    def add(self, name: str, seconds: float) -> None:
        self.phases[name] = round(self.phases.get(name, 0.0) + seconds, 3)
        self.counts[name] = self.counts.get(name, 0) + 1

    def timed(self, name: str, fn: Callable, pick: Callable | None = None) -> Callable:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if pick is not None and not pick(*args, **kwargs):
                return fn(*args, **kwargs)
            started = time.monotonic()
            try:
                return fn(*args, **kwargs)
            finally:
                self.add(name, time.monotonic() - started)
        return wrapper


def _first(args: tuple, kwargs: dict) -> str:
    return str(args[0]) if args else ""


@contextlib.contextmanager
def session(command: str, namespace: dict, ring: Path | None = None) -> Iterator[Recorder]:
    """Time the phases of one ship/finish; *namespace* is agent.py's globals."""
    rec = Recorder()
    if command not in TRACKED or os.environ.get("SMOOTHCAST_NO_TELEMETRY"):
        yield rec
        return
    saved: list[tuple[Any, str, Any]] = []

    def patch(owner: Any, key: str, name: str, pick: Callable | None = None) -> None:
        original = owner[key] if isinstance(owner, dict) else getattr(owner, key, None)
        if original is None:
            return
        saved.append((owner, key, original))
        wrapped = rec.timed(name, original, pick)
        if isinstance(owner, dict):
            owner[key] = wrapped
        else:
            setattr(owner, key, wrapped)

    try:
        for key, name in (("merge_origin_develop", "rebase"), ("run_headless_check", "checks"),
                          ("complete_ticket_pr", "pr_create_merge"),
                          ("release_after_merge", "release"),
                          ("recover_pending_pr", "pr_recover")):
            if key in namespace:
                patch(namespace, key, name)
        if "git" in namespace:
            patch(namespace, "git", "fetch", lambda *a, **k: _first(a, k) == "fetch")
        if "ship_patch" in namespace:
            patch(namespace["ship_patch"], "assign_shipment_patch", "patch_alloc")
        if "agent_network" in namespace:
            patch(namespace["agent_network"], "remote_command", "push",
                  lambda *a, **k: bool(a) and a[0][:1] == ["push"])
    except Exception:  # never let instrumentation break a lifecycle command
        pass
    tee, real = _Tee(sys.stdout), sys.stdout
    sys.stdout = tee
    started, wall = time.monotonic(), time.time()
    getattr(namespace.get("agent_leases"), "LAST_STATS", {}).clear()
    try:
        yield rec
    finally:
        sys.stdout = real
        for owner, key, original in reversed(saved):
            if isinstance(owner, dict):
                owner[key] = original
            else:
                setattr(owner, key, original)
        total = round(time.monotonic() - started, 3)
        record = {"v": 1, "ts": int(wall), "cmd": command, "total": total,
                  "phases": rec.phases, "calls": rec.counts,
                  "retries": max(0, rec.counts.get("patch_alloc", 1) - 1)}
        lease = dict(getattr(namespace.get("agent_leases"), "LAST_STATS", None) or {})
        if lease:
            record["lease"] = lease
        if getattr(rec, "exit_code", None) is not None:
            record["exit"] = rec.exit_code
            if rec.exit_code:
                record["refusal"] = scrub(" | ".join(tee.tail))
        target = ring or ring_path()
        if target is not None:
            append(record, target)


def run(command: str, namespace: dict, fn: Callable, args: Any) -> int:
    """Run ``fn(args)`` under :func:`session`, recording its exit code."""
    with session(command, namespace) as rec:
        code = 1
        try:
            code = fn(args)
            return code
        finally:
            rec.exit_code = code if isinstance(code, int) else 0
