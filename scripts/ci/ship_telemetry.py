"""Per-command phase timing for ``agent.py ship``/``finish`` (#2343).

Appends one JSON line per command to a bounded local ring
(``<git common dir>/sc-ship-telemetry.jsonl``). Only phase names, durations,
counts, exit code, and a scrubbed refusal tail are stored: absolute paths are
replaced and anything credential-shaped is dropped. Recording never raises and
never changes a lifecycle result.

Phases are exclusive and gapless (#8841): every second of a session belongs to
exactly one. ``mark(name)`` moves on to the next step; a timed call (checks,
push, fetch, ...) takes its own time out of the step around it.
``SMOOTHCAST_NO_TELEMETRY=1`` disables recording.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

RING_NAME = "sc-ship-telemetry.jsonl"
RING_MAX = 2000
TRACKED = ("ship", "finish")
_CURRENT: "Recorder | None" = None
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
    def __init__(self, base: str = "preflight") -> None:
        self.phases: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self.exit_code: int | None = None
        self.stack = [base]  # innermost phase last; [0] is the current mark
        self.since = time.monotonic()
        self.thread = threading.get_ident()

    def tick(self) -> None:
        """Charge the time since the last transition to the innermost phase."""
        now = time.monotonic()
        name = self.stack[-1]
        self.phases[name] = self.phases.get(name, 0.0) + now - self.since
        self.since = now

    def timed(self, name: str, fn: Callable, pick: Callable | None = None) -> Callable:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            # Worker threads overlap the main thread's wall time: never count them twice.
            if (threading.get_ident() != self.thread
                    or (pick is not None and not pick(*args, **kwargs))):
                return fn(*args, **kwargs)
            self.tick()
            self.stack.append(name)
            self.counts[name] = self.counts.get(name, 0) + 1
            try:
                return fn(*args, **kwargs)
            finally:
                self.tick()
                self.stack.pop()
        return wrapper


def mark(name: str) -> None:
    """Start the next step of the running session; a no-op outside one."""
    rec = _CURRENT
    if rec is not None and threading.get_ident() == rec.thread:
        rec.tick()
        rec.stack[0] = name


def _first(args: tuple, kwargs: dict) -> str:
    return str(args[0]) if args else ""


@contextlib.contextmanager
def session(command: str, namespace: dict, ring: Path | None = None) -> Iterator[Recorder]:
    """Time the phases of one ship/finish; *namespace* is agent.py's globals."""
    global _CURRENT
    rec = Recorder("finish" if command == "finish" else "preflight")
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
                          ("recover_pending_pr", "pr_recover"),
                          ("sync_owner_quietly", "sync_owner"), ("tests_for", "select_tests"),
                          ("attribute_failures", "attribute")):
            if key in namespace:
                patch(namespace, key, name)
        if "git" in namespace:
            patch(namespace, "git", "fetch", lambda *a, **k: _first(a, k) == "fetch")
        if "ship_slots" in namespace:  # the queue wait only, not the time the slot is held
            patch(namespace["ship_slots"], "acquire", "slot_wait")
        if "ship_impact" in namespace:
            for key, name in (("extra_tests", "impact_select"), ("reuse", "reuse_lookup"),
                              ("record_passes", "record_passes"), ("defer_unverified", "defer")):
                patch(namespace["ship_impact"], key, name)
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
    rec.since, outer, _CURRENT = started, _CURRENT, rec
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
        rec.tick()
        _CURRENT = outer
        total = round(rec.since - started, 3)
        record = {"v": 2, "ts": int(wall), "cmd": command, "total": total,
                  "phases": {k: round(v, 3) for k, v in rec.phases.items()}, "calls": rec.counts,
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
