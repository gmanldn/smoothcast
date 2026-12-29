"""Which files the saved Up Next list may still hold, for code about to delete one (#10307)."""
from __future__ import annotations

from pathlib import Path

import room_checkpoint
import room_journal


def held_items(checkpoint: Path) -> tuple[str, ...] | None:
    """Every file the saved queue may still hold; ``None`` when that is unknown, so delete nothing.

    While a journal is live it is the real queue and the saved copy may be out of date.
    Never changes the journal, so it is safe beside the journal's writer.
    """
    saved = room_checkpoint.load_checkpoint(checkpoint)
    if saved.error is not None:
        return None
    if not saved.journaled:
        return tuple(saved.items)
    recorded = room_journal.peek_items(checkpoint.with_name(room_journal.JOURNAL_NAME))
    return None if recorded is None else (*saved.items, *recorded)
