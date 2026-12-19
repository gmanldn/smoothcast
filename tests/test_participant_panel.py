import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import participant_panel as pp


def test_rows_show_name_role_age_and_protect_host():
    r = pp.rows([{"id": "1", "name": " Sam ", "role": "controller", "last_seen": 95},
                 {"id": "2", "name": "", "role": "weird", "last_seen": 0},
                 {"id": "3", "name": "Me", "role": "host", "last_seen": 99}], 100)
    by = {x["id"]: x for x in r}
    assert by["1"]["name"] == "Sam" and by["1"]["activity"] == "just now" and by["1"]["online"]
    assert by["2"]["name"] == "Guest" and by["2"]["role"] == "viewer" and not by["2"]["online"]
    assert by["2"]["activity"] == "1 min ago" and not by["3"]["can_change"]
    assert r[-1]["id"] == "2"                      # offline sorts last


def test_empty_state_is_helpful():
    assert "Share the room link" in pp.empty_message([]) and pp.empty_message([{}]) == ""


def test_policy_persists_atomically_and_never_defaults_to_host(tmp_path):
    f = tmp_path / "sub" / "policy.json"
    p = pp.Policy(f)
    assert p.role_for_new_guest() == "viewer" and not p.set_default_role("host")
    assert p.set_default_role("controller")
    p.set_locked(True)
    q = pp.Policy(f)
    assert q.default_role == "controller" and q.locked and q.role_for_new_guest() is None
    assert [x.name for x in f.parent.iterdir() if x.suffix != ".lock"] == ["policy.json"]


def test_corrupt_policy_falls_back_to_safe_defaults(tmp_path):
    f = tmp_path / "p.json"
    f.write_text("{nope")
    assert pp.Policy(f).default_role == "viewer"


import pytest


@pytest.mark.parametrize("payload", [
    b"{nope", b"", b"[]", b"null", b'"x"', b"\xff\xfe\x00",
    b"[" * 200000 + b"]" * 200000,                       # RecursionError in json
    b'{"pad":"' + b"a" * 10000 + b'","locked":false}',   # over the size cap
    b'{"default_role":"controller"}',                    # missing locked
    b'{"default_role":"controller","locked":"false"}',   # wrong type
    b'{"default_role":"controller","locked":0}',
])
def test_malformed_policy_fails_closed(tmp_path, payload):
    f = tmp_path / "p.json"
    f.write_bytes(payload)
    p = pp.Policy(f)
    assert p.locked and p.role_for_new_guest() is None
    assert p.default_role in ("viewer", "controller") and p.default_role != "host"


def test_bad_role_values_never_widen(tmp_path):
    f = tmp_path / "p.json"
    for role in ("host", ["viewer"], {"a": 1}, 7, None):
        f.write_text('{"default_role": %s, "locked": false}' % __import__("json").dumps(role))
        assert pp.Policy(f).default_role == "viewer"
    assert not pp.Policy(f).set_default_role(["controller"])


def test_missing_file_uses_open_defaults_and_unreadable_locks(tmp_path):
    assert not pp.Policy(tmp_path / "none.json").locked
    d = tmp_path / "dir.json"
    d.mkdir()
    assert pp.Policy(d).locked          # present but unreadable


def test_failed_save_rolls_back_role(tmp_path, monkeypatch):
    import store
    p = pp.Policy(tmp_path / "p.json")
    monkeypatch.setattr(store.Store, "write", lambda self, d: False)
    with pytest.raises(OSError):
        p.set_default_role("controller")
    assert p.default_role == "viewer"


def test_rows_survive_malformed_participants():
    nan, inf = float("nan"), float("inf")
    r = pp.rows([None, 5, "x", [], {"id": 1, "last_seen": nan}, {"id": 2, "last_seen": inf},
                 {"id": 3, "last_seen": True}, {"id": 4, "last_seen": 10 ** 400},
                 {"id": 5, "last_seen": 10 ** 12}, {"id": 6, "role": ["host"], "name": "x" * 500, "last_seen": 100}], 100)
    by = {x["id"]: x for x in r}
    assert set(by) == {"1", "2", "3", "4", "5", "6"}
    for i in "12345":
        assert by[i]["activity"] == "never" and not by[i]["online"]
    assert by["6"]["role"] == "viewer" and len(by["6"]["name"]) == 40 and by["6"]["online"]
    assert pp.rows("garbage", 1) == [] and pp.rows(None, 1) == []
    assert pp.age_label(float("nan")) == "never" and pp.age_label("1") == "never"


def _policy(tmp_path, body):
    f = tmp_path / "p.json"
    f.write_text(body)
    return pp.Policy(f)


def test_admit_guest_refuses_locked_room_without_registering(tmp_path):
    calls = []
    for body in ('{"default_role":"viewer","locked":true}', "{nope"):
        with pytest.raises(pp.GuestRefused) as e:
            pp.admit_guest(_policy(tmp_path, body), calls.append)
        assert e.value.status == 403 and e.value.code == "room.locked" and "unlock" in e.value.message
    assert calls == []


def test_admit_guest_none_policy_and_bad_role_refuse(tmp_path):
    calls = []
    with pytest.raises(pp.GuestRefused):
        pp.admit_guest(None, calls.append)

    class Odd:
        def role_for_new_guest(self):
            return "host"
    with pytest.raises(pp.GuestRefused):
        pp.admit_guest(Odd(), calls.append)
    assert calls == []


def test_admit_guest_registers_once_with_role(tmp_path):
    calls = []
    out = pp.admit_guest(_policy(tmp_path, '{"default_role":"controller","locked":false}'),
                         lambda r: calls.append(r) or "ok")
    assert out == "ok" and calls == ["controller"]
