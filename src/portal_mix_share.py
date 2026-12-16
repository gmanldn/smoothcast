"""Portal share ops for mix projects (#6854). Pure: ``(http_status, body)``, no I/O.

Kept apart from ``portal_mix_projects`` so each stays small. The portal route sends the ops in
``SHARE_OPS`` here, with the room's current per-participant permissions.
"""
from __future__ import annotations

from typing import Any

from mix_projects import MixProjects, ProjectError
from mix_sharing import ShareGrants

SHARE_OPS = {"share_preview", "share", "unshare", "shared_get"}


def _fail(code: int, error: str) -> tuple[int, dict[str, Any]]:
    return code, {"ok": False, "error": error}


def _text(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ProjectError("bad_" + key, f"{key} is required")
    return value


def handle(store: MixProjects, payload: dict, *, host: bool, shares: ShareGrants | None,
           actor: str = "", room_permissions: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    """The host and guests holding edit on the project may share. A grant gives the recipient
    access they would not otherwise have, capped at their room permission and rechecked on every
    ``shared_get``. Sharing never widens beyond what the sharer can reach."""
    if shares is None:
        return _fail(404, "unavailable")
    try:
        return _run(store, shares, payload, host=host, actor=actor,
                    room_permissions=room_permissions or {})
    except ProjectError as exc:
        return _fail(400, exc.code)


def _run(store: MixProjects, shares: ShareGrants, payload: dict, *, host: bool,
         actor: str, room_permissions: dict[str, str]) -> tuple[int, dict[str, Any]]:
    op = payload.get("op")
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
