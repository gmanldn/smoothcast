"""Queue search/filter visibility and summary label (#700)."""
from __future__ import annotations

from cast_widgets import fmt_time
from queue_component import QueueComponent


def refresh_queue_visibility(w) -> None:
    query = w.queue_search.get_text()
    # Use the same rendered rows and predicate as GTK's filter. No
    # metadata re-probe or filesystem access on each keystroke.
    visible = ([path for path in w.queue if w._queue_row_matches(path)]
               if query.strip() else w.queue)
    has_queue = bool(w.queue)
    w.queue_search.set_visible(has_queue)
    w.queue_empty.set_visible(not has_queue)
    w.queue_no_matches.set_visible(has_queue and not visible)
    w.queue_scroller.set_visible(bool(visible))
    w.queue_summary.set_visible(has_queue)
    if has_queue:
        total, known = QueueComponent.total_duration(w.queue_durations, visible)
        count = len(visible)
        label = f"{count} item{'s' if count != 1 else ''}"
        if query.strip():
            label += f" of {len(w.queue)} in queue"
        if total > 0:
            label += f" · {fmt_time(total)}{'' if known else '+'}"
        w.queue_summary.set_text(label)
