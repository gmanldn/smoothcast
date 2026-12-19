"""Permission table, lifecycle and persistence edge cases for guest passes (#374)."""
from __future__ import annotations

import json

import pytest

import guest_passes as gp


@pytest.mark.parametrize("scope, action, kind, expected", [
    ("queue", "queue_add", None, True), ("queue", "play", None, False),
    ("music", "queue_add", "audio", True), ("music", "queue_add", "video", False),
    ("music", "queue_add", None, False), ("music", "vote", "video", True),
    ("remote", "seek", None, True), ("remote", "upload", None, False),
    ("full", "upload", None, True), ("full", "receiver_select", None, True),
    ("full", "settings", None, False), ("full", "revoke", None, False),
    ("full", "pass_create", None, False), ("full", "library_manage", None, False),
    ("full", "pairing", None, False), ("full", "nonsense", None, False),
    ("admin", "play", None, False), ("", "", None, False),
])
def test_permission_table(scope, action, kind, expected):
    assert gp.allowed(scope, action, kind) is expected


def test_host_only_verbs_never_granted_to_any_scope():
    for scope in gp.SCOPES:
        for action in gp._HOST_ONLY - gp.TABLE[scope]:
            assert not gp.allowed(scope, action)


@pytest.mark.parametrize("scope, ttl, uses", [
    ("root", 60, 1), ("queue", 0, 1), ("queue", -5, 1), ("queue", gp.MAX_TTL_S + 1, 1),
    ("queue", 60, 0), ("queue", 60, 101),
])
def test_create_validates_settings(scope, ttl, uses):
    p = gp.Passes()
    assert p.create("x", scope, ttl, uses, 0) == (None, "Invalid pass settings.")
    assert p.items == {}


def test_create_boundaries_and_label_handling():
    p = gp.Passes()
    token, err = p.create("", "full", gp.MAX_TTL_S, 100, 10)
    assert token and err == ""
    (item,) = p.items.values()
    assert item["label"] == "Guest pass" and item["expires_at"] == 10 + gp.MAX_TTL_S
    long, _ = p.create("L" * 99, "queue", 1, 1, 10)
    assert any(v["label"] == "L" * 40 for v in p.items.values())
    assert gp._h(token) in p.items and token not in p.items  # only the hash is kept
    assert long != token


def test_create_cap_counts_only_live_passes():
    p = gp.Passes()
    for _ in range(gp.MAX_PASSES):
        assert p.create("a", "queue", 10, 1, 0)[0]
    assert p.create("a", "queue", 10, 1, 5) == (None, "Too many active passes.")
    token, _ = p.create("a", "queue", 10, 1, 10)  # all earlier ones expired exactly now
    assert token and len(p.items) == 1


def test_redeem_expiry_boundary_capacity_and_idempotent_device():
    p = gp.Passes()
    token, _ = p.create("g", "remote", 100, 2, 0)
    assert p.redeem("wrong", "d1", 1)[0] is None
    assert p.redeem(None, "d1", 1)[0] is None
    info, err = p.redeem(token, "d1", 1)
    assert err == "" and info["scope"] == "remote" and info["expires_at"] == 100
    assert p.redeem(token, "d1", 2)[0] is not None  # same device again does not consume a slot
    assert p.redeem(token, "d2", 2)[0] is not None
    assert p.redeem(token, "d3", 2) == (None, "This pass is full. Ask the host for another.")
    assert p.redeem(token, "d1", 99.9)[0] is not None
    assert p.redeem(token, "d1", 100)[0] is None  # expiry is exclusive


def test_validate_requires_prior_redemption_and_unexpired():
    p = gp.Passes()
    token, _ = p.create("g", "queue", 50, 3, 0)
    assert p.validate(token, "d1", 1) is None  # never redeemed
    p.redeem(token, "d1", 1)
    got = p.validate(token, "d1", 49)
    assert got is not None and got["scope"] == "queue"
    assert p.validate(token, "other", 49) is None
    assert p.validate(token, "d1", 50) is None
    assert p.validate("", "d1", 1) is None


def test_revoke_and_listing():
    p = gp.Passes()
    token, _ = p.create("one", "queue", 100, 3, 0)
    p.create("two", "music", 10, 1, 0)
    p.redeem(token, "d", 1)
    rows = {r["label"]: r for r in p.listing(5)}
    assert rows["one"]["devices"] == 1 and rows["one"]["expires_in"] == 95
    assert rows["two"]["expires_in"] == 5
    assert {r["label"] for r in p.listing(10)} == {"one"}  # expired hidden
    assert p.listing(1000) == []
    pid = rows["one"]["id"]
    assert p.revoke(pid) and not p.revoke(pid) and not p.revoke("nope")
    assert p.validate(token, "d", 1) is None


def test_join_url_keeps_token_in_fragment():
    url = gp.Passes.join_url("room.local:8080", "tok")
    assert url == "https://room.local:8080/join#pass=tok"
    assert "?" not in url


def test_persistence_roundtrip_and_hash_only_on_disk(tmp_path):
    path = tmp_path / "passes.json"
    p = gp.Passes(path)
    token, _ = p.create("keep", "queue", 100, 2, 0)
    p.redeem(token, "dev", 1)
    assert token not in path.read_text()
    again = gp.Passes(str(path))
    assert again.validate(token, "dev", 2)["scope"] == "queue"
    assert again.revoke(next(iter(again.items.values()))["id"])
    assert gp.Passes(path).items == {}


@pytest.mark.parametrize("payload", [
    "not json", "[]", json.dumps({"version": 99, "passes": {"h": {"id": "p"}}}),
    json.dumps({"version": gp.VERSION, "passes": []}),
])
def test_corrupt_or_foreign_store_starts_empty(tmp_path, payload):
    path = tmp_path / "passes.json"
    path.write_text(payload)
    assert gp.Passes(path).items == {}


def test_non_dict_entries_are_dropped_on_load(tmp_path):
    path = tmp_path / "passes.json"
    good = {"id": "p1", "label": "l", "scope": "queue", "expires_at": 5, "max_uses": 1, "uses": []}
    path.write_text(json.dumps({"version": gp.VERSION, "passes": {"a": good, "b": "junk", "c": 3}}))
    assert list(gp.Passes(path).items) == ["a"]
