"""Pure LAN upload activity summaries for the desktop room card; split from ``portal_uploads``."""
from __future__ import annotations


def _human_rate(value: int) -> str:
    rate = float(max(0, value))
    for unit in ("B/s", "KB/s", "MB/s"):
        if rate < 1024:
            return f"{rate:.0f} {unit}" if unit == "B/s" else f"{rate:.1f} {unit}"
        rate /= 1024
    return f"{rate:.1f} GB/s"


def format_portal_activity(uploads: list[dict]) -> str:
    """One-line summary of LAN client activity for the desktop shared-room card."""
    if not uploads:
        return "No client activity"
    parts = []
    for item in uploads[-3:]:
        name = item.get("name") or "video"
        phase = item.get("phase") or "receiving"
        client = item.get("client") or ""
        prefix = f"{client} · " if client else ""
        percent = int(item.get("percent") or 0)
        if phase in {"complete", "finalizing"}:
            parts.append(f"{prefix}{name}: received")
        elif phase == "casting":
            parts.append(f"{prefix}{name}: casting now ({percent}% received)")
        else:
            parts.append(f"{prefix}{name}: receiving {percent}% "
                         f"({_human_rate(int(item.get('bytes_per_second') or 0))})")
    return "  •  ".join(parts)


def stale_early_casts(casting: dict, *, now: float, busy: bool,
                      now_playing: str | None, grace: float) -> list[str]:
    """Early casts that are neither still starting nor playing, past the grace.

    ``casting`` maps upload id to ``(path, started_monotonic)``. A cast the GUI
    never actually started is reported so the finished file can be cast instead.
    """
    stale = []
    for upload_id, (path, started) in casting.items():
        if busy or now_playing == path or now - started < grace:
            continue
        stale.append(upload_id)
    return stale
