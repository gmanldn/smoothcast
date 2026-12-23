"""Gap-filling error-path tests for guest_url, lan_tls_policy, resident_profiles,
room_event_replay and find_schema (complements their existing test files)."""
from __future__ import annotations

import os
import stat
from types import SimpleNamespace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import find_schema
import guest_url
import lan_tls_policy
import resident_profiles
import room_event_replay


# -- guest_url --------------------------------------------------------------
@pytest.mark.parametrize("url", ["http://[::1/x", "http://a.example:99999/x", "http://a.example:abc/"])
def test_validate_malformed_authority_is_not_valid(url):
    assert guest_url.validate(url) == (None, "That link is not valid.")


def test_validate_rejects_non_str_and_blank_and_overlong():
    assert guest_url.validate(None)[0] is None and guest_url.validate("  ")[0] is None
    assert guest_url.validate("http://a.example/" + "x" * guest_url.MAX_LEN)[1] == "That link is too long."


def test_revalidate_resolved_empty_private_and_garbage_addresses():
    url = "http://media.example/a.mp4"
    assert guest_url.revalidate_resolved(url, [])[1] == "The link could not be resolved."
    assert guest_url.revalidate_resolved(url, ["10.0.0.1"])[1] == "The link now points to a private address."
    assert guest_url.revalidate_resolved(url, ["not-an-ip"])[1] == "The link resolved to an invalid address."
    assert guest_url.revalidate_resolved(url, ["93.184.216.34"]) == (True, "")
    assert guest_url.revalidate_resolved("http://localhost/", ["93.184.216.34"])[0] is False


def test_redirect_target_bounds_downgrade_and_resolution():
    pub = ["93.184.216.34"]
    cur = "https://a.example/x"
    assert guest_url.redirect_target(cur, "/y", guest_url.MAX_REDIRECTS, pub)[1] == "The link redirected too many times."
    assert guest_url.redirect_target(cur, "http://b.example/", 0, pub)[1] == "The link redirected to an insecure address."
    assert guest_url.redirect_target(cur, "/y", 0, ["192.168.1.1"])[0] is None
    assert guest_url.redirect_target(cur, "/y", 0, pub) == ("https://a.example/y", "")
    assert guest_url.redirect_target("http://a.example/x", "https://b.example/", 4, pub)[0] == "https://b.example/"
    assert guest_url.redirect_target(cur, "http://[::1/", 0, pub)[0] is None


def test_summary_hides_query_credentials_and_truncates():
    assert guest_url.summary("http://u:p@a.example/p?token=1#f") == "a.example/p"
    long = guest_url.summary("http://a.example/" + "x" * 80)
    assert long.endswith("…") and len(long) == len("a.example") + 38
    assert guest_url.summary("http://[::1/") == "link"


# -- lan_tls_policy -----------------------------------------------------------
@pytest.mark.parametrize("addr,ok", [
    ("192.168.1.5", True), ("169.254.1.1", True), ("fe80::1", True),
    ("0.0.0.0", False), ("::", False), ("127.0.0.1", False), ("8.8.8.8", False),
    ("tv.local", False), ("", False),
])
def test_bind_ok(addr, ok):
    assert lan_tls_policy.bind_ok(addr)[0] is ok


def test_key_file_ok_missing_directory_and_permissions(tmp_path):
    assert lan_tls_policy.key_file_ok(str(tmp_path / "none"))[1] == "The private key file can't be read."
    assert "regular file" in lan_tls_policy.key_file_ok(str(tmp_path))[1]
    key = tmp_path / "k.pem"
    key.write_text("x")
    os.chmod(key, 0o644)
    ok, why = lan_tls_policy.key_file_ok(str(key))
    if os.name == "posix":
        assert ok is False and "chmod 600" in why
    else:
        # Windows chmod cannot express ACL permissions.
        assert (ok, why) == (True, "")
    os.chmod(key, 0o600)
    assert lan_tls_policy.key_file_ok(str(key)) == (True, "")


@pytest.mark.parametrize("mode,allowed", [(0o600, True), (0o644, False), (0o640, False), (0o604, False)])
def test_key_file_posix_permission_policy_on_every_host(monkeypatch, mode, allowed):
    # Inject only the OS stat interface of this pure policy module.
    monkeypatch.setattr(lan_tls_policy, "os", SimpleNamespace(
        name="posix", stat=lambda path: SimpleNamespace(st_mode=stat.S_IFREG | mode)))
    ok, why = lan_tls_policy.key_file_ok("key.pem")
    assert ok is allowed
    assert ("chmod 600" in why) is not allowed


def test_cert_ok_window_and_name_matching():
    ok = lan_tls_policy.cert_ok
    assert "not valid yet" in ok(100, 200, ["tv.lan"], "tv.lan", 99)[1]
    assert "expired" in ok(100, 200, ["tv.lan"], "tv.lan", 201)[1]
    assert ok(100, 200, ["TV.lan"], "tv.lan.", 150)[0] is True
    assert ok(100, 200, ["192.168.1.5"], "192.168.1.5", 150)[0] is True
    assert ok(100, 200, ["::ffff:192.168.1.5", "fe80:0:0::1"], "fe80::1", 150)[0] is True
    assert ok(100, 200, ["*.home.lan"], "tv.home.lan", 150)[0] is True
    assert ok(100, 200, ["*.home.lan"], "a.b.home.lan", 150)[0] is False
    assert ok(100, 200, ["*.home.lan"], "home.lan", 150)[0] is False
    assert ok(100, 200, ["*.home.lan"], "localhost", 150)[0] is False
    assert ok(100, 200, ["*.1.5"], "192.168.1.5", 150)[0] is False  # wildcards never match IPs
    assert ok(100, 200, ["not-an-ip", "10.0.0.1"], "10.0.0.2", 150)[0] is False


@pytest.mark.parametrize("left,text", [(15, ""), (14, "14 days"), (0, "0 days"), (-1, "")])
def test_expiry_warning_boundaries(left, text):
    now = 1_000_000.0
    got = lan_tls_policy.expiry_warning(now + left * 86400 + 5, now)
    assert (text in got) if text else got == ""


def test_redirect_ok_and_cookie_flags():
    assert lan_tls_policy.redirect_ok("https://TV.lan/x", "tv.lan")
    assert not lan_tls_policy.redirect_ok("http://tv.lan/", "tv.lan")
    assert not lan_tls_policy.redirect_ok("https://evil.example/", "tv.lan")
    assert not lan_tls_policy.redirect_ok("https://tv.lan.evil.example/", "tv.lan")
    assert lan_tls_policy.cookie_flags(True).endswith("; Secure")
    assert "Secure" not in lan_tls_policy.cookie_flags(False)
    assert "certificate" in lan_tls_policy.trust_note()


# -- resident_profiles ----------------------------------------------------------
@pytest.fixture
def residents(tmp_path, monkeypatch):
    monkeypatch.setattr(resident_profiles, "_N", 16)  # keep scrypt cheap; logic is cost-independent
    return resident_profiles.Residents(tmp_path / "r.json")


def test_add_rename_reject_blank_duplicate_and_cap(residents, monkeypatch):
    assert residents.add("   ") is None and residents.add(None) is None
    a = residents.add("Ann")
    assert residents.add("ANN") is None
    b = residents.add("Bob")
    assert residents.rename(a, "bob") is False
    assert residents.rename(a, "ANN") is True          # own name, different case
    assert residents.rename("nope", "x") is False and residents.rename(b, "  ") is False
    monkeypatch.setattr(resident_profiles, "MAX_RESIDENTS", 2)
    assert residents.add("Cy") is None


def test_set_pin_validation_and_clear(residents):
    rid = residents.add("Ann")
    assert residents.set_pin("missing", "1234") is False
    for bad in ("123", "123456789", "12a4", "", " 1234"):
        assert residents.set_pin(rid, bad) is False
    assert residents.set_pin(rid, "1234") is True and residents.public()[0]["has_pin"] is True
    assert residents.set_pin(rid, None) is True and residents.public()[0]["has_pin"] is False


def test_verify_paths_lockout_window_and_reset(residents):
    rid = residents.add("Ann")
    assert residents.verify("zz", "1", 0)[0] is False
    assert residents.verify(rid, None, 0) == (True, "")        # no PIN set
    residents.set_pin(rid, "1234")
    assert residents.verify(rid, None, 0)[0] is False          # non-str PIN counts as a miss
    for t in range(1, resident_profiles.MAX_FAILS):
        assert residents.verify(rid, "0000", t)[0] is False
    assert "Too many" in residents.verify(rid, "1234", 10)[1]  # correct PIN refused while locked
    later = resident_profiles.LOCK_S + 100
    assert residents.verify(rid, "1234", later) == (True, "")
    residents.verify(rid, "bad", later + 1)
    assert residents.verify(rid, "1234", later + 2) == (True, "")  # success clears failures


def test_delete_persists_and_reload_filters_junk(tmp_path):
    path = tmp_path / "r.json"
    r = resident_profiles.Residents(path)
    rid = r.add("Ann", color="#123456789abcdef", kid=1)
    assert r.items[rid]["color"] == "#12345678" and r.items[rid]["kid"] is True
    assert resident_profiles.Residents(path).public()[0]["name"] == "Ann"
    assert r.delete(rid) is True and r.delete(rid) is False
    assert resident_profiles.Residents(path).items == {}
    path.write_text('{"version": 99, "residents": {"a": {"name": "x"}}}')
    assert resident_profiles.Residents(path).items == {}


def test_save_failure_raises(residents, monkeypatch):
    monkeypatch.setattr(resident_profiles.store.Store, "write", lambda self, data: False)
    with pytest.raises(OSError):
        residents.add("Ann")


def test_public_sorted_case_insensitively(residents):
    for n in ("bob", "Ann", "cy"):
        residents.add(n)
    assert [p["name"] for p in residents.public()] == ["Ann", "bob", "cy"]


# -- room_event_replay ------------------------------------------------------------
EPOCH = "0123456789abcdef"


@pytest.mark.parametrize("epoch", ["short", "G" * 16, "0123456789ABCDEF", ""])
def test_ledger_rejects_bad_epoch(epoch):
    with pytest.raises(ValueError):
        room_event_replay.RoomEventLedger(epoch=epoch)


def test_publish_requires_participant_and_tags_epoch_and_resync():
    led = room_event_replay.RoomEventLedger(epoch=EPOCH)
    with pytest.raises(ValueError):
        led.publish("", {})
    frame = led.publish("p", {"a": 1}, resync="full")
    assert frame.startswith(f"id: {EPOCH}:1\n".encode())
    assert b'"stream_resync":"full"' in frame and EPOCH.encode() in frame


@pytest.mark.parametrize("last,reason", [
    ("x" * 49, "invalid"), (12345, "invalid"), ("nonsense", "invalid"),
    (f"{EPOCH}:0", "invalid"), (f"{EPOCH}:01", "invalid"),
    ("fedcba9876543210:1", "restarted"), (f"{EPOCH}:99", "gap"),
])
def test_replay_rejections(last, reason):
    led = room_event_replay.RoomEventLedger(epoch=EPOCH)
    led.publish("p", {})
    assert led.replay("p", last) == ((), reason)


def test_replay_none_and_empty_mean_fresh_connection():
    led = room_event_replay.RoomEventLedger(epoch=EPOCH)
    assert led.replay("p", None) == ((), None) and led.replay("p", "") == ((), None)


def test_replay_is_per_participant_and_never_leaks_other_ids():
    led = room_event_replay.RoomEventLedger(epoch=EPOCH)
    f1 = led.publish("a", {})
    led.publish("b", {})
    f3 = led.publish("a", {})
    frames, why = led.replay("a", f"{EPOCH}:1")
    assert why is None and frames == (f3,)
    assert led.replay("b", f"{EPOCH}:1") == ((), "gap")     # seq 1 belongs to a
    assert f1 not in frames


def test_oversize_frame_not_retained_and_history_bounded(monkeypatch):
    led = room_event_replay.RoomEventLedger(epoch=EPOCH)
    big = led.publish("p", {"x": "y" * (room_event_replay._FRAME_LIMIT + 1)})
    assert len(big) > room_event_replay._FRAME_LIMIT
    assert led.replay("p", f"{EPOCH}:1") == ((), "gap")
    for _ in range(room_event_replay._HISTORY_LIMIT + 5):
        led.publish("p", {})
    assert len(led._frames) == room_event_replay._HISTORY_LIMIT
    assert led.replay("p", f"{EPOCH}:2") == ((), "gap")      # evicted


def test_forget_and_clear():
    led = room_event_replay.RoomEventLedger(epoch=EPOCH)
    led.publish("a", {})
    led.publish("b", {})
    led.forget("a")
    assert [k[0] for k in led._frames] == ["b"]
    led.clear()
    assert not led._frames


# -- find_schema -----------------------------------------------------------------
HEX = "0123456789abcdef0123456789abcdef01234567"


def test_infohash_hex_prefixes_and_magnet():
    f = find_schema.canonical_infohash
    assert f(HEX.upper()) == HEX and f(f"urn:btih:{HEX}") == HEX and f(f" BTIH:{HEX} ") == HEX
    assert f(f"magnet:?xt=urn:btih:{HEX}&dn=x") == HEX
    assert f(5) is None and f("") is None and f("zz" * 20) is None


def test_infohash_base32_decodes_to_hex():
    import base64
    raw = bytes(range(20))
    b32 = base64.b32encode(raw).decode()
    assert find_schema.canonical_infohash(b32.lower()) == raw.hex()


@pytest.mark.parametrize("magnet", [
    f"magnet:?xt=urn:btih:{HEX}&xt=urn:btih:{HEX}",          # two xt
    "magnet:?xt=urn:sha1:abc", "magnet:?dn=x",
    f"magnet://host/?xt=urn:btih:{HEX}", f"magnet:path?xt=urn:btih:{HEX}",
    f"magnet:?xt=urn:btih:{HEX}#frag",
    f"magnet:?xt=urn:btih:{HEX}&dn=a b", f"magnet:?xt=urn:btih:{HEX}&dn=\x01",
    "magnet:?xt=urn:btih:" + HEX + "&dn=" + "x" * 1500,
    "magnet:?" + "&".join(f"k{i}=v" for i in range(81)) + f"&xt=urn:btih:{HEX}",
])
def test_infohash_rejects_hostile_magnets(magnet):
    assert find_schema.canonical_infohash(magnet) is None


@pytest.mark.parametrize("value,expected", [
    (0, None), (-1, None), (True, None), (float("inf"), None), (float("nan"), None),
    (1e400, None), (10, 10.0), ("", None), ("junk", None), ("0001-01-01T00:00:00Z", None),
    ("1970-01-01T00:00:00Z", None), ("2024-01-01T00:00:00Z", 1704067200.0),
    ("2024-01-01T00:00:00", 1704067200.0), ("2024-01-01T00:00:00+01:00", 1704063600.0),
    (10**400, None), (None, None), ([1], None),
])
def test_instant(value, expected):
    assert find_schema._instant(value) == expected
