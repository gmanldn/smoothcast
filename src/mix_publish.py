"""Deliberate publication of one project revision to the room catalogue (#6856). Pure.

A publication names an exact revision, needs explicit host confirmation of a preview that matches
that revision, is idempotent per request id, reports failure truthfully, and can be withdrawn
without touching source media. It never distributes outside the room and never starts playback.
"""
from __future__ import annotations

from typing import Any

from mix_projects import ProjectError

STATES = ("pending", "published", "failed", "withdrawn")


def preview(project: dict[str, Any], audience: str, subtitle: str | None) -> dict[str, Any]:
    """Everything the host confirms: revision, branding, subtitle choice and audience."""
    if audience != "room":  # no external audience exists; never default to one
        raise ProjectError("audience_invalid", "Publishing is for this room only")
    branding = (project.get("presentation") or {}).get("branding") or {}
    return {"project": project["id"], "revision": project["revision"], "name": project["name"],
            "title": branding.get("title") or project["name"], "artwork": branding.get("artwork") or None,
            "subtitle": subtitle or None, "audience": "room", "media": list(project.get("media", []))}


class Publications:
    def __init__(self) -> None:
        self._by_project: dict[str, dict[str, Any]] = {}
        self._seen: dict[str, dict[str, Any]] = {}

    def begin(self, request_id: str, shown: dict[str, Any], current_revision: int, host: bool,
              confirmed: bool) -> dict[str, Any]:
        """Start a publication; ``shown`` must be the preview the host actually confirmed."""
        if request_id in self._seen:
            return {**self._seen[request_id], "duplicate": True}
        if not host:
            raise ProjectError("host_only", "Only the host can publish")
        if confirmed is not True:
            raise ProjectError("not_confirmed", "Confirm the preview before publishing")
        if shown["revision"] != current_revision:
            raise ProjectError("stale_revision", "The project changed after the preview; review it again")
        existing = self._by_project.get(shown["project"])
        if existing and existing["state"] in ("pending", "published") and existing["revision"] == shown["revision"]:
            result = {"state": existing["state"], "revision": existing["revision"], "item": existing.get("item")}
        else:
            entry = {"state": "pending", "revision": shown["revision"], "item": None, "request": request_id}
            self._by_project[shown["project"]] = entry
            result = {"state": "pending", "revision": shown["revision"], "item": None}
        self._seen[request_id] = result
        return dict(result)

    def finish(self, project_id: str, item: str | None, error: str = "") -> dict[str, Any]:
        """Record the real outcome of ingestion; a failure never claims a catalogue item."""
        entry = self._by_project.get(project_id)
        if entry is None or entry["state"] != "pending":
            raise ProjectError("not_pending", "Nothing is waiting to be published")
        if item and not error:
            entry.update(state="published", item=item)
        else:
            entry.update(state="failed", item=None, error=error or "ingest_failed")
        return {k: v for k, v in entry.items() if k != "request"}

    def withdraw(self, project_id: str) -> dict[str, Any]:
        """Remove the listing only; source media and the project are untouched."""
        entry = self._by_project.get(project_id)
        if entry is None or entry["state"] != "published":
            raise ProjectError("not_published", "This project is not published")
        item = entry["item"]
        entry.update(state="withdrawn", item=None)
        return {"state": "withdrawn", "withdrawn_item": item}

    def status(self, project_id: str) -> dict[str, Any]:
        entry = self._by_project.get(project_id)
        return {"state": "unpublished"} if entry is None else {k: v for k, v in entry.items() if k != "request"}
