"""Share ops on mix projects: host and edit guests share, grants gate guest access (#6854)."""
import portal_mix_projects as projects
import portal_mix_share as ops
from mix_projects import MixProjects
from mix_sharing import ShareGrants


def _rig(tmp_path):
    store = MixProjects(tmp_path / "mix.json")
    pid = projects.handle(store, {"op": "create", "name": "Night"}, host=True)[1]["project"]["id"]
    return store, ShareGrants(), pid


def _share(store, shares, pid, **kw):
    base = {"op": "share", "id": pid, "recipients": ["g1"], "permission": "edit",
            "request_id": "r1", "base_revision": 1}
    return ops.handle(store, {**base, **kw.pop("payload", {})}, host=kw.pop("host", True), shares=shares,
                      actor=kw.pop("actor", ""), room_permissions=kw.pop("rooms", {"g1": "edit", "g2": "view"}))


def test_host_shares_and_guest_gets_only_the_granted_view(tmp_path):
    store, shares, pid = _rig(tmp_path)
    code, body = _share(store, shares, pid)
    assert code == 200 and body["results"][0]["permission"] == "edit"
    code, body = ops.handle(store, {"op": "shared_get", "id": pid}, host=False, shares=shares,
                            actor="g1", room_permissions={"g1": "edit"})
    assert code == 200 and body["project"]["permission"] == "edit"
    code, body = ops.handle(store, {"op": "shared_get", "id": pid}, host=False, shares=shares,
                            actor="g2", room_permissions={"g2": "view"})
    assert (code, body["error"]) == (400, "share_denied")


def test_grant_is_capped_at_room_permission_and_dropped_when_member_leaves(tmp_path):
    store, shares, pid = _rig(tmp_path)
    _share(store, shares, pid, payload={"recipients": ["g2"]})
    def got(rooms):
        return ops.handle(store, {"op": "shared_get", "id": pid}, host=False, shares=shares,
                          actor="g2", room_permissions=rooms)
    assert got({"g2": "view"})[1]["project"]["permission"] == "view"
    assert got({})[0] == 400  # removed from the room: access gone on the next fetch


def test_guest_with_edit_share_may_share_but_view_guest_may_not(tmp_path):
    store, shares, pid = _rig(tmp_path)
    _share(store, shares, pid)
    rooms = {"g1": "edit", "g2": "view"}
    code, body = _share(store, shares, pid, host=False, actor="g1", rooms=rooms,
                        payload={"recipients": ["g2"], "request_id": "r2"})
    assert code == 200 and body["results"][0]["permission"] == "view"
    code, body = _share(store, shares, pid, host=False, actor="g2", rooms=rooms,
                        payload={"request_id": "r3"})
    assert (code, body["error"]) == (403, "share_forbidden")


def test_stale_revision_is_rejected_and_unshare_revokes(tmp_path):
    store, shares, pid = _rig(tmp_path)
    code, body = _share(store, shares, pid, payload={"base_revision": 9})
    assert (code, body["error"]) == (409, "stale_revision")
    _share(store, shares, pid)
    out = ops.handle(store, {"op": "unshare", "id": pid, "participant": "g1"}, host=True, shares=shares)
    assert out == (200, {"ok": True, "revoked": True})
    assert ops.handle(store, {"op": "shared_get", "id": pid}, host=False, shares=shares,
                      actor="g1", room_permissions={"g1": "edit"})[0] == 400


def test_preview_lists_recipients_without_granting(tmp_path):
    store, shares, pid = _rig(tmp_path)
    code, body = ops.handle(store, {"op": "share_preview", "id": pid, "recipients": ["g1", "x"],
                                    "permission": "edit"}, host=True, shares=shares,
                            room_permissions={"g1": "view"})
    assert code == 200 and body["blocked"] == ["x"] and body["recipients"][0]["permission"] == "view"
    assert shares.access(pid, "g1", {"g1": "view"}) == ""
