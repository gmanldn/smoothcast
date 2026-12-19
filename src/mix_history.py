"""Bounded per-project undo/redo for mix edits (#6852). Pure: no I/O, network or playback.

An edit is a pair of section snapshots (``mix``, ``subtitle``, ``presentation`` only), so undo
can never touch transport, sharing or publication. One drag is one edit (``begin`` then
``commit``; ``cancel`` leaves nothing), a new edit clears redo, history is bounded per project
and across projects, and a conflicting project revision drops the stale stacks.
"""
from __future__ import annotations

import copy
import json
from collections import OrderedDict
from typing import Any

from mix_projects import SECTIONS, ProjectError

MAX_ENTRIES = 100
MAX_PROJECTS = 20
MAX_STATE_BYTES = 65536


def _state(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict) or not set(raw) <= set(SECTIONS):
        raise ProjectError("history_state_invalid", "Edits may only change mix, subtitle or presentation")
    try:
        text = json.dumps(raw, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        raise ProjectError("history_state_invalid", "Edit state must be plain data") from None
    if len(text) > MAX_STATE_BYTES:
        raise ProjectError("history_state_too_large", "Edit state is too large to keep in history")
    return json.loads(text)


class _Stacks:
    def __init__(self, revision: int) -> None:
        self.revision = revision
        self.undo: list[dict] = []
        self.redo: list[dict] = []
        self.gesture: dict | None = None


class MixHistory:
    def __init__(self, limit: int = MAX_ENTRIES, projects: int = MAX_PROJECTS) -> None:
        self._limit, self._projects = max(1, int(limit)), max(1, int(projects))
        self._by_project: OrderedDict[str, _Stacks] = OrderedDict()

    def _stacks(self, project_id: str, revision: int) -> _Stacks:
        stacks = self._by_project.get(project_id)
        if stacks is None or stacks.revision != revision:  # first sight, or another client saved
            stacks = self._by_project[project_id] = _Stacks(revision)
        self._by_project.move_to_end(project_id)
        while len(self._by_project) > self._projects:
            self._by_project.popitem(last=False)
        return stacks

    def committed(self, project_id: str, revision: int) -> None:
        """This client's own save advanced the revision: keep the stacks."""
        if project_id in self._by_project:
            self._by_project[project_id].revision = revision

    def record(self, project_id: str, revision: int, label: str, before: object, after: object) -> bool:
        """Push one finished edit; False when it changed nothing. Clears redo."""
        before, after = _state(before), _state(after)
        if before == after:
            return False
        stacks = self._stacks(project_id, revision)
        stacks.undo.append({"label": str(label)[:80], "before": before, "after": after})
        del stacks.undo[:-self._limit]
        stacks.redo.clear()
        return True

    def begin(self, project_id: str, revision: int, label: str, before: object) -> None:
        self._stacks(project_id, revision).gesture = {"label": label, "before": _state(before)}

    def commit(self, project_id: str, revision: int, after: object) -> bool:
        stacks = self._stacks(project_id, revision)
        gesture, stacks.gesture = stacks.gesture, None
        return gesture is not None and self.record(project_id, revision, gesture["label"], gesture["before"], after)

    def cancel(self, project_id: str, revision: int) -> None:
        self._stacks(project_id, revision).gesture = None

    def next_undo(self, project_id: str, revision: int) -> str | None:
        stacks = self._stacks(project_id, revision)
        return stacks.undo[-1]["label"] if stacks.undo else None

    def next_redo(self, project_id: str, revision: int) -> str | None:
        stacks = self._stacks(project_id, revision)
        return stacks.redo[-1]["label"] if stacks.redo else None

    def undo(self, project_id: str, revision: int) -> dict[str, Any]:
        stacks = self._stacks(project_id, revision)
        if not stacks.undo:
            return {"status": "empty"}
        entry = stacks.undo.pop()
        stacks.redo.append(entry)
        return {"status": "ok", "label": entry["label"], "state": copy.deepcopy(entry["before"])}

    def redo(self, project_id: str, revision: int) -> dict[str, Any]:
        stacks = self._stacks(project_id, revision)
        if not stacks.redo:
            return {"status": "empty"}
        entry = stacks.redo.pop()
        stacks.undo.append(entry)
        return {"status": "ok", "label": entry["label"], "state": copy.deepcopy(entry["after"])}
