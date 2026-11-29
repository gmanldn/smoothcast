"""GTK-free queue accessibility refresh when playback changes (#449).

The row builder owns initial labels.  During a playback handoff retained rows
must have their spoken status and CSS updated without rebuilding the ListBox.
Only the previous and current media rows can change; unchanged state is O(1).
"""
from __future__ import annotations

def sync_rows(window, gtk) -> None:
    """Synchronise current/queued row labels on the GTK owner thread."""
    previous = getattr(window, "_queue_accessibility_current", None)
    current = window.now_playing
    if previous == current:
        return
    window._queue_accessibility_current = current
    items = getattr(window, "_queue_items_by_path", {})
    for path in (previous, current):
        item = items.get(path) if path is not None else None
        if item is not None:
            item.current = path == current
