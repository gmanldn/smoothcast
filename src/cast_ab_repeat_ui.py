"""A–B repeat marking actions for the session transport.

Extracted from ``cast_session.py`` unchanged so that module stays within its
INV-011 read budget; the methods run on the same ``SessionMixin`` instance.
"""
from __future__ import annotations

import ab_repeat_marks


class AbRepeatUiMixin:
    def _ab_current_position(self) -> tuple[float | None, float]:
        preview = self.session is None and self._preview_path is not None and not self.external
        duration = self.tracker.duration or (self.media.duration if self.media else 0.0)
        return (self._preview_position if preview else self.tracker.value(), duration)
    def _mark_ab_start(self) -> None:
        position, duration = self._ab_current_position()
        outcome = ab_repeat_marks.mark_a(self.ab_repeat, position, duration)
        if outcome.ok:
            self._sync_ab_labels()
        self.toast(outcome.message, error=not outcome.ok)
    def _mark_ab_end(self) -> None:
        position, duration = self._ab_current_position()
        outcome = ab_repeat_marks.mark_b(self.ab_repeat, position, duration)
        if outcome.ok:
            self._sync_ab_labels()
        self.toast(outcome.message, error=not outcome.ok)
    def _clear_ab_repeat(self) -> None:
        self._reset_ab_repeat()
        self.toast("A–B repeat cleared")
    def _portal_ab_repeat(self, op: str) -> ab_repeat_marks.Outcome:
        """Room command entry: same marks as the buttons, without a desktop toast."""
        position, duration = self._ab_current_position()
        outcome = ab_repeat_marks.apply(self.ab_repeat, op, position, duration)
        self._sync_ab_labels()
        return outcome
    def _sync_ab_labels(self) -> None:
        if getattr(self, "mark_a_button", None) is not None:
            labels = ab_repeat_marks.view(self.ab_repeat)
            self.mark_a_button.set_label(labels["a_label"])
            self.mark_b_button.set_label(labels["b_label"])
    def _reset_ab_repeat(self) -> None:
        repeat = getattr(self, "ab_repeat", None)
        if repeat is not None:
            repeat.clear()
        if getattr(self, "mark_a_button", None) is not None:
            self.mark_a_button.set_label("Mark A")
            self.mark_b_button.set_label("Mark B")
