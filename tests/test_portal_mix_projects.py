"""Portal-facing mix project operations: authority, validation, stale saves (#6851)."""
import portal_mix_projects as ops
from mix_projects import MixProjects


def _store(tmp_path):
    return MixProjects(tmp_path / "mix.json")


def test_only_the_host_may_change_projects_but_anyone_may_read(tmp_path):
    s = _store(tmp_path)
    code, body = ops.handle(s, {"op": "create", "name": "Night"}, host=True)
    assert code == 200 and body["project"]["name"] == "Night"
    pid = body["project"]["id"]
    for op in ("create", "save", "save_media", "rename", "switch", "apply"):
        code, body = ops.handle(s, {"op": op, "id": pid, "base_revision": 1, "name": "x"}, host=False)
        assert (code, body["error"]) == (403, "host_only")
    assert len(s.list()) == 1
    code, body = ops.handle(s, {"op": "list"}, host=False)
    assert code == 200 and body["current"] == pid and [p["name"] for p in body["projects"]] == ["Night"]


def test_stale_save_is_a_conflict_that_changes_nothing(tmp_path):
    s = _store(tmp_path)
    pid = ops.handle(s, {"op": "create", "name": "A"}, host=True)[1]["project"]["id"]
    ok = ops.handle(s, {"op": "save", "id": pid, "base_revision": 1, "media": ["m1"]}, host=True)
    assert ok == (200, {"ok": True, "status": "saved", "revision": 2})
    code, body = ops.handle(s, {"op": "save", "id": pid, "base_revision": 1, "media": ["m2"]}, host=True)
    assert (code, body["status"], body["revision"]) == (409, "conflict", 2)
    assert s.get(pid)["media"] == ["m1"]


def test_stale_switch_is_a_conflict_and_does_not_select_project(tmp_path):
    s = _store(tmp_path)
    first = ops.handle(s, {"op": "create", "name": "A"}, host=True)[1]["project"]
    second = ops.handle(s, {"op": "create", "name": "B"}, host=True)[1]["project"]
    assert ops.handle(s, {"op": "save", "id": first["id"], "base_revision": 1,
                          "media": ["m1"]}, host=True)[0] == 200

    code, body = ops.handle(s, {"op": "switch", "id": first["id"],
                                "base_revision": 1}, host=True)
    assert (code, body["status"], body["revision"]) == (409, "conflict", 2)
    assert s.current_id() == second["id"]


def test_save_media_requires_current_queue_and_project_revisions(tmp_path):
    s = _store(tmp_path)
    project = ops.handle(s, {"op": "create", "name": "A", "mix": {"trim": 1}}, host=True)[1]["project"]
    payload = {"op": "save_media", "id": project["id"], "base_revision": 1,
               "queue_revision": 7, "media": ["m1"]}
    assert ops.handle(s, payload, host=True)[0] == 503  # unavailable snapshot fails closed
    code, body = ops.handle(s, payload, host=True, available=["m1"], queue_revision=8)
    assert (code, body["error"]) == (409, "queue_changed")
    code, body = ops.handle(s, payload, host=True, available=["m1"], queue_revision=7)
    assert (code, body["status"], body["revision"]) == (200, "saved", 2)
    assert s.get(project["id"])["media"] == ["m1"] and s.get(project["id"])["mix"] == {"trim": 1}
    payload = {**payload, "base_revision": 2, "queue_revision": 8, "media": ["m2"]}
    code, body = ops.handle(s, payload, host=True, available=["m1"], queue_revision=8)
    assert (code, body["error"], body["missing"]) == (409, "media_changed", ["m2"])
    assert s.get(project["id"])["media"] == ["m1"]


def test_invalid_input_is_a_typed_400_never_a_traceback(tmp_path):
    s = _store(tmp_path)
    for payload in ({"op": "nope"}, {"op": "create", "name": ""}, {"op": "create", "name": 5},
                    {"op": "save", "id": "x", "base_revision": "1"}, {"op": "save", "id": 3, "base_revision": 1},
                    {"op": "create", "name": "ok", "media": "abc"}, {}, None, []):
        code, body = ops.handle(s, payload, host=True)
        assert code == 400 and body["ok"] is False and isinstance(body["error"], str), payload


def test_missing_name_taken_and_failed_writes_map_to_distinct_statuses(tmp_path, monkeypatch):
    s = _store(tmp_path)
    assert ops.handle(s, {"op": "switch", "id": "nope", "base_revision": 1}, host=True)[0] == 404
    ops.handle(s, {"op": "create", "name": "A"}, host=True)
    code, body = ops.handle(s, {"op": "create", "name": "a"}, host=True)
    assert (code, body["status"], body["reason"]) == (409, "refused", "name_taken")
    monkeypatch.setattr(s, "_mutate", lambda change: {"status": "failed", "reason": "disk_full"})
    code, body = ops.handle(s, {"op": "create", "name": "B"}, host=True)
    assert (code, body["status"], body["reason"]) == (503, "failed", "disk_full")


def test_get_reports_which_media_is_missing_without_dropping_it(tmp_path):
    s = _store(tmp_path)
    pid = ops.handle(s, {"op": "create", "name": "A", "media": ["m1", "m2"]}, host=True)[1]["project"]["id"]
    code, body = ops.handle(s, {"op": "get", "id": pid}, host=False, available=["m1"])
    assert code == 200 and body["project"]["media"] == ["m1", "m2"]
    assert body["media"]["missing"] == ["m2"] and body["media"]["present"] == ["m1"]
    assert ops.handle(s, {"op": "get", "id": "nope"}, host=False)[0] == 404


def test_apply_uses_current_revision_and_returns_confirmed_host_settings(tmp_path):
    s = _store(tmp_path)
    created = ops.handle(s, {"op": "create", "name": "Night",
                             "mix": {"audio": "original"},
                             "subtitle": {"subs": "auto"}}, host=True)[1]["project"]
    calls = []
    def apply(sections):
        calls.append(sections)
        return {"audio": "original"}

    code, body = ops.handle(s, {"op": "apply", "id": created["id"],
                                "base_revision": 1}, host=True,
                           apply_choices=apply)
    assert code == 200 and body == {"ok": True, "revision": 1,
                                    "settings": {"audio": "original"}}
    assert calls == [{"mix": {"audio": "original"}, "subtitle": {"subs": "auto"}}]
    code, body = ops.handle(s, {"op": "apply", "id": created["id"],
                                "base_revision": 2}, host=True,
                           apply_choices=apply)
    assert (code, body["error"]) == (409, "conflict") and len(calls) == 1


def test_apply_fails_closed_without_host_setting_owner(tmp_path):
    s = _store(tmp_path)
    created = ops.handle(s, {"op": "create", "name": "Night",
                             "mix": {"audio": "original"}}, host=True)[1]["project"]
    code, body = ops.handle(s, {"op": "apply", "id": created["id"],
                                "base_revision": 1}, host=True)
    assert (code, body["error"]) == (503, "unavailable")
