"""Portal operations for named mix projects (#6851, slice 2).

One pure function maps a decoded request onto ``MixProjects`` and returns
``(http_status, body)``. Reads are open to any joined session; changes are
host-only because a project is room-level state. Stale writes are a typed 409
and failed saves are a typed 503, so the UI never shows ``saved`` for either.
The HTTP adapter injects the host-settings writer for ``apply``.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

from pathlib import Path

from mix_projects import MixProjects, ProjectError, SECTIONS, resolve_media
from mix_sharing import ShareGrants

_STORE: dict[str, MixProjects] = {}


def store_path() -> Path:
    import paths
    return paths.state_dir() / "mix-projects.json"


def shared_store() -> MixProjects:
    """One store per file; ``MixProjects`` itself is stateless between calls."""
    path = store_path()
    key = str(path)
    if key not in _STORE:
        _STORE[key] = MixProjects(path)
    return _STORE[key]

_WRITES = {"create", "save", "rename", "switch", "apply"}
_STATUS = {"saved": 200, "conflict": 409, "refused": 409, "missing": 404, "failed": 503}


def _fail(code: int, error: str) -> tuple[int, dict[str, Any]]:
    return code, {"ok": False, "error": error}


def _text(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ProjectError("bad_" + key, f"{key} is required")
    return value


def _revision(payload: dict) -> int:
    value = payload.get("base_revision")
    if type(value) is not int or value < 1:
        raise ProjectError("bad_base_revision", "base_revision must be a positive integer")
    return value


def _content(payload: dict) -> tuple[Any, dict[str, Any]]:
    return payload.get("media", ()), {k: payload[k] for k in SECTIONS if k in payload}


def _report(result: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    status = result.get("status")
    return _STATUS.get(status, 500) if isinstance(status, str) else 500, {"ok": status == "saved", **result}


_SHARE_OPS = {"share_preview", "share", "unshare", "shared_get"}


def _share(store: MixProjects, shares: ShareGrants | None, payload: dict, op: str, *, host: bool,
           actor: str, room_permissions: dict[str, str]) -> tuple[int, dict[str, Any]]:
    """Share ops (#6854). The host and guests holding edit on the project may share; a grant gives
    the recipient access they would not otherwise have, capped at their room permission and
    rechecked on every ``shared_get``. Sharing never widens beyond what the sharer can reach."""
    if shares is None:
        return _fail(404, "unavailable")
    project_id = _text(payload, "id")
    project = store.get(project_id)
    if project is None:
        return _fail(404, "missing")
    held = shares.access(project_id, actor, room_permissions)
    if op == "shared_get":
        return 200, {"ok": True, "project": shares.shared_view(project, "edit" if host else held)}
    if not (host or held == "edit"):
        return _fail(403, "share_forbidden")
    if op == "unshare":
        return 200, {"ok": True, "revoked": shares.revoke(project_id, _text(payload, "participant"))}
    recipients = payload.get("recipients")
    if not isinstance(recipients, list) or not recipients or not all(isinstance(r, str) for r in recipients):
        raise ProjectError("bad_recipients", "recipients must be a list of participants")
    requested = payload.get("permission", "view")
    if op == "share_preview":
        return 200, {"ok": True, **shares.preview(project_id, project["revision"], recipients,
                                                   requested, room_permissions)}
    request_id = _text(payload, "request_id")
    if payload.get("base_revision") != project["revision"]:
        return 409, {"ok": False, "error": "stale_revision", "revision": project["revision"]}
    results = [{"participant": r, **shares.grant(f"{request_id}:{r}", project_id, project["revision"], r,
                                                 requested, room_permissions, actor)}
               for r in dict.fromkeys(recipients)]
    return 200, {"ok": True, "results": results}


def handle(store: MixProjects, payload: object, *, host: bool,
           available: Iterable[str] | None = None,
           apply_choices: Callable[[dict[str, Any]], object] | None = None,
           shares: ShareGrants | None = None, actor: str = "",
           room_permissions: dict[str, str] | None = None
           ) -> tuple[int, dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("op"), str):
        return _fail(400, "bad_request")
    op = payload["op"]
    if op in _SHARE_OPS:
        try:
            return _share(store, shares, payload, op, host=host, actor=actor,
                          room_permissions=room_permissions or {})
        except ProjectError as exc:
            return _fail(400, exc.code)
    if op in _WRITES and not host:
        return _fail(403, "host_only")
    try:
        if op == "list":
            return 200, {"ok": True, "projects": store.list(), "current": store.current_id()}
        if op == "get":
            project = store.get(_text(payload, "id"))
            if project is None:
                return _fail(404, "missing")
            body = {"ok": True, "project": project}
            if available is not None:  # unknown availability is not reported as missing
                body["media"] = resolve_media(project, available)
            return 200, body
        if op == "create":
            media, sections = _content(payload)
            return _report(store.create(payload.get("name"), media, **sections))
        if op == "save":
            media, sections = _content(payload)
            return _report(store.save(_text(payload, "id"), _revision(payload), media, **sections))
        if op == "rename":
            return _report(store.rename(_text(payload, "id"), _revision(payload), payload.get("name")))
        if op == "switch":
            return _report(store.switch(_text(payload, "id")))
        if op == "apply":
            project = store.get(_text(payload, "id"))
            if project is None:
                return _fail(404, "missing")
            revision = _revision(payload)
            if project["revision"] != revision:
                return _fail(409, "conflict")
            if apply_choices is None:
                return _fail(503, "unavailable")
            settings = apply_choices({
                "mix": project.get("mix", {}),
                "subtitle": project.get("subtitle", {}),
            })
            if not isinstance(settings, dict):
                return _fail(503, "unavailable")
            return 200, {"ok": True, "revision": revision, "settings": settings}
    except ProjectError as exc:
        return _fail(400, exc.code)
    return _fail(400, "unknown_op")
