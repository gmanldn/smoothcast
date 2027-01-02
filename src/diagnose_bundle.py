"""Redacted diagnostics bundle writer (#698 slice). Local only; nothing is uploaded.

``write_bundle`` collects versions, injected capability facts and the retained cast
attempts (already redacted by ``attempt_log``) into one JSON file the user can
review and attach. Every string passes through ``redact`` again as a last guard.
"""
from __future__ import annotations

import json
import platform
import sys
from pathlib import Path

import attempt_log
import store


def _redact_tree(value):
    if isinstance(value, str):
        return attempt_log.redact(value)
    if isinstance(value, dict):
        return {str(k): _redact_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_tree(v) for v in value]
    return value


def collect(root: Path, *, app_version: str = "", capabilities: dict | None = None,
            latency=None, activity: list | None = None,
            activity_summary: dict | None = None) -> dict:
    """``latency`` is an optional ``latency_stats.Stats``; its percentiles and buckets ride along (numbers only).

    ``activity`` is the bounded local install activity history (already allowlisted
    by ``install_store``); it is re-redacted here as a last guard. ``activity_summary``
    is the matching per-type counts.
    """
    try:
        import supervisor_health
        supervised = supervisor_health.live_snapshot()   # exhausted/STUCK services (#2815)
    except Exception:  # noqa: BLE001 - a probe must never block the bundle
        supervised = None
    try:
        import command_trace
        commands = command_trace.recent()   # this process's bounded control-command ring (#4455)
    except Exception:  # noqa: BLE001 - a probe must never block the bundle
        commands = []
    import lookup_reason
    return _redact_tree({
        **({"supervisor": supervised} if supervised is not None else {}),
        "command_traces": commands,
        "lookup_reasons": lookup_reason.summary(),  # fixed labels and counts; never a title or path
        "latency": {"summary": latency.summary(), **latency.snapshot()} if latency is not None else {},
        "app_version": app_version,
        "python": sys.version.split()[0],
        "platform": platform.system(),
        "capabilities": capabilities or {},
        "attempts": attempt_log.bundle(root),
        "activity": activity or [],
        "activity_summary": activity_summary or {"total": 0, "by_type": {}},
    })


def write_bundle(root: Path, dest: Path, **kwargs) -> Path:
    """Write the bundle to ``dest`` (0600) and return it; the caller tells the user where it is."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(collect(Path(root), **kwargs), indent=2, sort_keys=True)
    store.replace_bytes(dest, text.encode("utf-8"))   # atomic, owner-only (#701)
    return dest


def default_kwargs(root: Path) -> dict:
    """Collect arguments shared by the saved bundle and the on-screen preview (#5145)."""
    import latency_stats
    import version
    try:
        import install_store
        activity, summary = install_store.recent_activity(limit=100), install_store.activity_summary()
    except Exception:  # noqa: BLE001 - an unavailable diagnostics store must not block the bundle
        activity, summary = [], {"total": 0, "by_type": {}}
    return {"app_version": version.__version__, "latency": latency_stats.load(Path(root)),
            "activity": activity, "activity_summary": summary}


def write_default(root: Path, dest_dir: Path, *, now: float | None = None) -> Path:
    """Write a bundle into ``dest_dir`` with the cache's latency stats and current version (GUI + CLI)."""
    import time
    dest = Path(dest_dir) / f"smoothcast-diagnostics-{int(now if now is not None else time.time())}.json"
    return write_bundle(root, dest, **default_kwargs(root))
