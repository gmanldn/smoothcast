"""Project sharing grants (#6854): idempotence, ceilings, recheck on access, no privilege leaks."""
import pytest

from mix_projects import ProjectError
from mix_sharing import ShareGrants, effective

ROOM = {"guest1": "edit", "guest2": "view"}


def test_effective_permission_is_capped_by_the_room_and_never_host():
    assert effective("edit", "view") == "view" and effective("view", "edit") == "view"
    assert effective("edit", None) == ""
    with pytest.raises(ProjectError):
        effective("host", "edit")


def test_preview_shows_revision_recipients_and_blocked_before_confirming():
    p = ShareGrants().preview("p", 4, ["guest1", "guest2", "gone", "guest1"], "edit", ROOM)
    assert p["revision"] == 4
    assert p["recipients"] == [{"participant": "guest1", "permission": "edit"},
                               {"participant": "guest2", "permission": "view"},
                               {"participant": "gone", "permission": ""}]
    assert p["blocked"] == ["gone"]


def test_retry_with_the_same_request_id_never_duplicates_a_grant():
    g = ShareGrants()
    first = g.grant("r1", "p", 2, "guest1", "view", ROOM, "host")
    again = g.grant("r1", "p", 2, "guest1", "view", ROOM, "host")
    assert first["status"] == "granted" and again["duplicate"] is True
    assert sum(map(len, g._grants.values())) == 1


def test_grant_to_someone_outside_the_room_is_denied_not_stored():
    g = ShareGrants()
    assert g.grant("r", "p", 1, "stranger", "view", ROOM, "host") == {"status": "denied", "reason": "not_in_room"}
    assert g.access("p", "stranger", {"stranger": "edit"}) == ""


def test_host_cannot_share_to_themselves():
    with pytest.raises(ProjectError) as e:
        ShareGrants().grant("r", "p", 1, "host", "view", {"host": "edit"}, "host")
    assert e.value.code == "share_self"


def test_access_is_rechecked_so_revocation_removal_and_downgrade_apply_immediately():
    g = ShareGrants()
    g.grant("r", "p", 1, "guest1", "edit", ROOM, "host")
    assert g.access("p", "guest1", ROOM) == "edit"
    assert g.access("p", "guest1", {"guest1": "view"}) == "view"      # downgraded mid-session
    assert g.access("p", "guest1", {}) == ""                          # removed from the room
    assert g.revoke("p", "guest1") is True and g.access("p", "guest1", ROOM) == ""
    assert g.revoke("p", "guest1") is False


def test_shared_view_has_only_project_content_and_refuses_without_access():
    project = {"id": "p", "name": "N", "revision": 3, "media": ["m1"], "mix": {"eq": 1},
               "path": "/home/host/secret", "token": "abc"}
    view = ShareGrants().shared_view(project, "view")
    assert view == {"id": "p", "name": "N", "revision": 3, "permission": "view", "media": ["m1"], "mix": {"eq": 1}}
    with pytest.raises(ProjectError):
        ShareGrants().shared_view(project, "")
