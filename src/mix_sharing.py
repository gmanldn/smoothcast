"""Project sharing grants within one room (#6854). Pure: no I/O, network or playback.

Sharing a project lets named room members open it; it is not joining a room, a download or a
public link. Grants are idempotent per request id, name a project revision, never exceed the
member's room permission, and are rechecked against current room membership on every open or
media fetch, so a removed guest or a downgrade takes effect mid-session.
"""
from __future__ import annotations

from typing import Any, Iterable

from mix_projects import ProjectError

PERMISSIONS = ("view", "edit")  # never "host": authority is not transferable by sharing
_RANK = {"view": 1, "edit": 2}
MAX_GRANTS = 200


def effective(requested: object, ceiling: object) -> str:
    """The permission a recipient really gets: the lower of the grant and their room permission."""
    if requested not in _RANK:
        raise ProjectError("permission_invalid", "Choose view or edit")
    if ceiling not in _RANK:
        return ""  # recipient may not even view in this room
    return requested if _RANK[requested] <= _RANK[ceiling] else str(ceiling)


class ShareGrants:
    def __init__(self) -> None:
        self._grants: dict[str, dict[str, dict[str, Any]]] = {}  # project -> participant -> grant
        self._seen: dict[str, dict[str, Any]] = {}  # request id -> result

    def preview(self, project_id: str, revision: int, recipients: Iterable[str],
                requested: str, room_permissions: dict[str, str]) -> dict[str, Any]:
        """What confirmation shows: revision, each recipient and the permission they would get."""
        rows = [{"participant": p, "permission": effective(requested, room_permissions.get(p))}
                for p in dict.fromkeys(recipients)]
        return {"project": project_id, "revision": revision, "recipients": rows,
                "blocked": [r["participant"] for r in rows if not r["permission"]]}

    def grant(self, request_id: str, project_id: str, revision: int, participant: str,
              requested: str, room_permissions: dict[str, str], host: str) -> dict[str, Any]:
        if request_id in self._seen:
            return {**self._seen[request_id], "duplicate": True}  # retry never double-grants
        if participant == host:
            raise ProjectError("share_self", "The host already has this project")
        permission = effective(requested, room_permissions.get(participant))
        if not permission:
            result = {"status": "denied", "reason": "not_in_room"}
        else:
            per_project = self._grants.setdefault(project_id, {})
            if participant not in per_project and sum(map(len, self._grants.values())) >= MAX_GRANTS:
                raise ProjectError("too_many_grants", "Too many shares; revoke some first")
            per_project[participant] = {"permission": permission, "revision": revision}
            result = {"status": "granted", "permission": permission, "revision": revision}
        self._seen[request_id] = result
        return result

    def revoke(self, project_id: str, participant: str) -> bool:
        return self._grants.get(project_id, {}).pop(participant, None) is not None

    def access(self, project_id: str, participant: str, room_permissions: dict[str, str]) -> str:
        """Current permission, rechecked against the room now ('' = none). Used on open and fetch."""
        grant = self._grants.get(project_id, {}).get(participant)
        if grant is None:
            return ""
        return effective(grant["permission"], room_permissions.get(participant))

    def shared_view(self, project: dict[str, Any], permission: str) -> dict[str, Any]:
        """Only what a recipient may see: no paths, credentials or host-only fields."""
        if permission not in _RANK:
            raise ProjectError("share_denied", "You do not have access to this project")
        return {"id": project["id"], "name": project["name"], "revision": project["revision"],
                "permission": permission, "media": list(project.get("media", [])),
                **{k: project[k] for k in ("mix", "subtitle", "presentation") if k in project}}
