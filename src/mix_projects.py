"""Named mix projects: a pure, revisioned store (#6851, slice 1).

A project is a name plus references to existing media ids and plain mix,
subtitle and presentation settings. It is not room identity or receiver
state, and loading one never starts playback or export. This module has no
UI, network or playback dependency; the portal API wires it in later.

Saving is optimistic: ``save`` names the revision the editor last saw. The
result is ``saved`` only after the write is durable, ``conflict`` when another
client advanced the revision, and ``failed`` (with the typed reason) when the
write did not complete. A failed or conflicting save changes nothing.
"""
from __future__ import annotations

import unicodedata
import uuid
from pathlib import Path
from typing import Any, Iterable

from store import Store

SCHEMA = 1
MAX_NAME = 80
MAX_PROJECTS = 200
MAX_MEDIA = 500
SECTIONS = ("mix", "subtitle", "presentation")


class ProjectError(ValueError):
    """Invalid request; ``code`` is stable for the API layer."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def clean_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise ProjectError("name_invalid", "Project name must be text")
    name = " ".join(unicodedata.normalize("NFC", raw).split())
    if not name:
        raise ProjectError("name_empty", "Give the project a name")
    if len(name) > MAX_NAME:
        raise ProjectError("name_too_long", f"Project names are at most {MAX_NAME} characters")
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        raise ProjectError("name_invalid", "Project name contains control characters")
    return name


def _content(media: object, sections: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(media, (list, tuple)) or len(media) > MAX_MEDIA \
            or not all(isinstance(m, str) and 0 < len(m) <= 256 for m in media):
        raise ProjectError("media_invalid", "Media must be a bounded list of media ids")
    out: dict[str, Any] = {"media": list(dict.fromkeys(media))}
    for key in SECTIONS:
        value = sections.get(key, {})
        if not isinstance(value, dict):
            raise ProjectError("section_invalid", f"{key} must be an object")
        out[key] = dict(value)
    return out


def _summary(project: dict) -> dict[str, Any]:
    return {"id": project["id"], "name": project["name"], "revision": project["revision"]}


class MixProjects:
    def __init__(self, path: Path | str) -> None:
        self._store = Store(path, SCHEMA)

    # -- reads -------------------------------------------------------------
    def _data(self) -> dict[str, Any]:
        data = self._store.read({"projects": {}, "current": ""})
        if not isinstance(data.get("projects"), dict):
            data["projects"] = {}
        return data

    def list(self) -> list[dict[str, Any]]:
        projects = self._data()["projects"].values()
        return sorted((_summary(p) for p in projects), key=lambda p: (p["name"].casefold(), p["id"]))

    def get(self, project_id: str) -> dict[str, Any] | None:
        project = self._data()["projects"].get(project_id)
        return _copy(project) if project else None

    def current_id(self) -> str:
        data = self._data()
        current = data.get("current", "")
        return current if current in data["projects"] else ""

    # -- writes ------------------------------------------------------------
    def _mutate(self, change) -> dict[str, Any]:
        """Run *change(data)* under the store lock; report ``failed`` unless durable."""
        outcome: dict[str, Any] = {}

        def apply(data: dict) -> None:
            if not isinstance(data.get("projects"), dict):
                data["projects"] = {}
            outcome.update(change(data))

        if not self._store.update(apply, {"projects": {}, "current": ""}):
            return {"status": "failed", "reason": self._store.last_error or "io_error"}
        return outcome

    def create(self, name: object, media: Iterable[str] = (), **sections: Any) -> dict[str, Any]:
        clean = clean_name(name)
        content = _content(media, sections)

        def change(data: dict) -> dict[str, Any]:
            projects = data["projects"]
            if len(projects) >= MAX_PROJECTS:
                return {"status": "refused", "reason": "too_many_projects"}
            if _taken(projects, clean):
                return {"status": "refused", "reason": "name_taken"}
            project = {"id": uuid.uuid4().hex, "name": clean, "revision": 1, **content}
            projects[project["id"]] = project
            data["current"] = project["id"]
            return {"status": "saved", "project": _copy(project)}

        return self._mutate(change)

    def save(self, project_id: str, base_revision: int, media: Iterable[str] = (),
             **sections: Any) -> dict[str, Any]:
        content = _content(media, sections)

        def change(data: dict) -> dict[str, Any]:
            project = data["projects"].get(project_id)
            if project is None:
                return {"status": "missing"}
            if project["revision"] != base_revision:
                return {"status": "conflict", "revision": project["revision"]}
            project.update(content, revision=project["revision"] + 1)
            return {"status": "saved", "revision": project["revision"]}

        return self._mutate(change)

    def save_media(self, project_id: str, base_revision: int,
                   media: Iterable[str]) -> dict[str, Any]:
        """Replace only the saved media references at the observed revision."""
        content = _content(media, {})

        def change(data: dict[str, Any]) -> dict[str, Any]:
            project = data["projects"].get(project_id)
            if project is None:
                return {"status": "missing"}
            if project["revision"] != base_revision:
                return {"status": "conflict", "revision": project["revision"]}
            project.update(media=content["media"], revision=project["revision"] + 1)
            return {"status": "saved", "revision": project["revision"]}

        return self._mutate(change)

    def rename(self, project_id: str, base_revision: int, name: object) -> dict[str, Any]:
        clean = clean_name(name)

        def change(data: dict) -> dict[str, Any]:
            projects = data["projects"]
            project = projects.get(project_id)
            if project is None:
                return {"status": "missing"}
            if project["revision"] != base_revision:
                return {"status": "conflict", "revision": project["revision"]}
            if _taken(projects, clean, except_id=project_id):
                return {"status": "refused", "reason": "name_taken"}
            project.update(name=clean, revision=project["revision"] + 1)
            return {"status": "saved", "revision": project["revision"]}

        return self._mutate(change)

    def switch(self, project_id: str, base_revision: int) -> dict[str, Any]:
        """Select the current project only when its observed revision is current."""
        def change(data: dict) -> dict[str, Any]:
            project = data["projects"].get(project_id)
            if project is None:
                return {"status": "missing"}
            if project["revision"] != base_revision:
                return {"status": "conflict", "revision": project["revision"]}
            data["current"] = project_id
            return {"status": "saved"}

        return self._mutate(change)


def resolve_media(project: dict[str, Any], available: Iterable[str]) -> dict[str, list[str]]:
    """Split a project's media into present and missing ids; never substitutes."""
    have = set(available)
    media = project.get("media", [])
    return {"present": [m for m in media if m in have], "missing": [m for m in media if m not in have]}


def _taken(projects: dict, name: str, except_id: str = "") -> bool:
    folded = name.casefold()
    return any(p["name"].casefold() == folded and pid != except_id for pid, p in projects.items())


def _copy(project: dict) -> dict[str, Any]:
    return {**project, "media": list(project["media"]),
            **{k: dict(project.get(k, {})) for k in SECTIONS}}
