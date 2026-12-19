"""ShareLedger persistence, sanitising, bounds and ask/want rules (injected clock)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import share_ledger as sl
from share_ledger import ShareLedger, entry_id


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        self.t += 1.0
        return self.t


@pytest.fixture
def ledger(tmp_path):
    return ShareLedger(tmp_path, clock=Clock())


def _write(tmp_path, payload):
    (tmp_path / sl.FILE_NAME).write_text(
        payload if isinstance(payload, str) else json.dumps(payload), "utf-8")


def test_entry_id_is_stable_opaque_and_not_the_upload_id():
    a = entry_id("secret-upload")
    assert a == entry_id("secret-upload") and len(a) == 20
    assert "secret" not in a and a != entry_id("other")


def test_text_strips_control_chars_truncates_and_rejects_non_str():
    assert sl._text("a\x00b\nc\x7f", 10) == "abc\x7f"
    assert sl._text("  hello  ", 3) == "h"  # truncates before stripping
    assert sl._text("  hello  ", 9) == "hello"
    assert sl._text(None, 5) == "" and sl._text(5, 5) == ""


def test_started_complete_roundtrip_persists(tmp_path, monkeypatch):
    # Exercise real exclusive, adjacent temporary creation on every platform.
    # Windows st_mode does not report the ACL; retain the actual POSIX assertion
    # where mode bits have their intended meaning.
    created = []
    mkstemp = sl.store.tempfile.mkstemp

    def observed_mkstemp(*args, **kwargs):
        fd, name = mkstemp(*args, **kwargs)
        path = Path(name)
        if path.parent == tmp_path and path.name.startswith(f".{sl.FILE_NAME}-"):
            created.append(path)
            if os.name == "posix":
                assert os.fstat(fd).st_mode & 0o777 == 0o600
        return fd, name

    monkeypatch.setattr(sl.store.tempfile, "mkstemp", observed_mkstemp)
    clock = Clock()
    led = ShareLedger(tmp_path, clock=clock)
    led.note_started("u1", " Film\x00.mkv ", 123, "Ann\n", "p1")
    assert led.entries()[0]["state"] == "receiving"
    led.note_complete("u1")
    again = ShareLedger(tmp_path, clock=clock)
    row = again.entries()[0]
    assert row["state"] == "complete" and row["name"] == "Film.mkv"
    assert row["contributor"] == "Ann" and row["size"] == 123
    assert len(created) >= 2 and len(set(created)) == len(created)
    assert all(not path.exists() for path in created)
    if os.name == "posix":
        assert os.stat(again.path).st_mode & 0o777 == 0o600


@pytest.mark.parametrize("uid,name", [("", "x"), (None, "x"), ("u", ""), ("u", "\x01\x02"), ("u", 5)])
def test_note_started_ignores_invalid(ledger, uid, name):
    ledger.note_started(uid, name, 1)
    assert ledger.entries() == []


@pytest.mark.parametrize("size,expected", [(5, 5), (-1, 0), ("9", 0), (True, 0), (None, 0), (1.5, 0)])
def test_note_started_size_sanitised(ledger, size, expected):
    ledger.note_started("u", "n", size)
    assert ledger.entries()[0]["size"] == expected


def test_receiving_becomes_incomplete_after_restart_and_can_recover(tmp_path):
    led = ShareLedger(tmp_path, clock=Clock())
    led.note_started("u", "n", 1)
    again = ShareLedger(tmp_path, clock=Clock())
    assert again.entries()[0]["state"] == "incomplete"
    again.note_complete("u")
    assert again.entries()[0]["state"] == "complete"


def test_stopped_marks_incomplete_but_never_downgrades_complete(ledger):
    ledger.note_started("a", "a", 1)
    ledger.note_started("b", "b", 1)
    ledger.note_complete("b")
    ledger.note_stopped("a")
    ledger.note_stopped("b")
    ledger.note_stopped("missing")
    ledger.note_complete("missing")
    states = {e["upload_id"]: e["state"] for e in ledger.entries()}
    assert states == {"a": "incomplete", "b": "complete"}


def test_same_state_does_not_bump_updated_at(ledger):
    ledger.note_started("a", "a", 1)
    before = ledger.entries()[0]["updated_at"]
    ledger.note_stopped("a")
    ledger.note_stopped("a")
    mid = ledger.entries()[0]["updated_at"]
    assert mid > before
    ledger.note_stopped("a")
    assert ledger.entries()[0]["updated_at"] == mid


def test_entries_newest_first_and_detached(ledger):
    ledger.note_started("a", "a", 1)
    ledger.note_started("b", "b", 1)
    rows = ledger.entries()
    assert [r["upload_id"] for r in rows] == ["b", "a"]
    rows[0]["name"] = "mutated"
    assert ledger.entries()[0]["name"] == "b"


def test_ask_by_public_id_and_default_name(ledger):
    ledger.note_started("u", "n", 1, participant="p")
    pid = entry_id("u")
    assert ledger.ask("nope", "x") is None
    got = ledger.ask(pid, "\x01")
    assert got["asked_by"] == "Someone" and got["asked_at"] > 0
    assert ledger.ask(pid, "Bob")["asked_by"] == "Bob"
    got["asked_by"] = "changed"
    assert ledger.entries()[0]["asked_by"] == "Bob"


def test_dismiss_requires_matching_participant_and_open_ask(ledger):
    ledger.note_started("u", "n", 1, participant="p")
    pid = entry_id("u")
    assert ledger.dismiss(pid, "p") is False  # nothing asked yet
    ledger.ask(pid, "Bob")
    assert ledger.dismiss(pid, "") is False
    assert ledger.dismiss(pid, "other") is False
    assert ledger.dismiss("nope", "p") is False
    assert ledger.dismiss(pid, "p") is True
    row = ledger.entries()[0]
    assert row["asked_by"] == "" and row["asked_at"] == 0.0


def test_dismiss_with_blank_participant_entry_never_matches(ledger):
    ledger.note_started("u", "n", 1)
    ledger.ask(entry_id("u"), "Bob")
    assert ledger.dismiss(entry_id("u"), "") is False


def test_complete_clears_asks_for_same_name_and_size_only(ledger):
    ledger.note_started("old", "f.mkv", 10)
    ledger.note_started("diff", "f.mkv", 11)
    ledger.note_started("new", "f.mkv", 10)
    for u in ("old", "diff", "new"):
        ledger.ask(entry_id(u), "Bob")
    ledger.note_complete("new")
    by = {e["upload_id"]: e["asked_by"] for e in ledger.entries()}
    assert by == {"old": "", "diff": "Bob", "new": ""}


def test_wants_add_validate_and_remove(ledger):
    assert ledger.want("k", "Song", "o" * 300, "Host", "Ann") is True
    w = ledger.wants()["k"]
    assert w["name"] == "Song" and len(w["origin"]) == 128 and w["by"] == "Ann"
    w["name"] = "mutated"
    assert ledger.wants()["k"]["name"] == "Song"
    assert ledger.want("", "n", "", "", "") is False
    assert ledger.want("x" * 129, "n", "", "", "") is False
    assert ledger.want("k2", "  ", "", "", "") is False
    assert ledger.want("k3", None, "", "", "") is False
    ledger.unwant("k")
    ledger.unwant("k")  # absent: no error
    assert ledger.wants() == {}


def test_entries_capped_keeping_most_recent(tmp_path, monkeypatch):
    monkeypatch.setattr(sl, "MAX_ENTRIES", 3)
    led = ShareLedger(tmp_path, clock=Clock())
    for i in range(5):
        led.note_started(f"u{i}", f"n{i}", 1)
    assert [e["upload_id"] for e in led.entries()] == ["u4", "u3", "u2"]
    assert len(json.loads(led.path.read_text())["entries"]) == 3


def test_share_tokens_survive_restart_and_revoke_with_entry(ledger, tmp_path):
    ledger.note_started("upload", "archive.tar", 10, storage_only=True)
    ledger.note_complete("upload")
    token = ledger.share_token("upload")
    assert len(token) == 43
    assert ledger.share_token("upload") == token

    restored = ShareLedger(tmp_path, clock=Clock())
    assert restored.resolve_share(token) == "upload"
    assert restored.remove(entry_id("upload")) is True
    assert restored.resolve_share(token) is None


def test_potential_share_recipients_are_bounded_and_durable(ledger, tmp_path, monkeypatch):
    ledger.note_started("upload", "archive.tar", 10, storage_only=True)
    ledger.note_complete("upload")
    recipients = [f"{index:032x}" for index in range(64)]
    for node in recipients:
        assert ledger.record_share_recipient("upload", node)
    assert ledger.record_share_recipient("upload", recipients[0])  # idempotent at capacity
    assert not ledger.record_share_recipient("upload", "f" * 31)
    assert not ledger.record_share_recipient("upload", "f" * 32)

    restored = ShareLedger(tmp_path, clock=Clock())
    assert restored.entries()[0]["issued_to"] == recipients


def test_revocations_are_atomic_bounded_idempotent_and_durable(ledger, tmp_path, monkeypatch):
    import share_ledger_revocations

    origin, peer, digest = "a" * 32, "b" * 32, "c" * 64
    ledger.note_started("upload", "archive.tar", 10, storage_only=True, source_digest=digest)
    ledger.note_complete("upload")
    token = ledger.share_token("upload")
    assert ledger.record_share_recipient("upload", peer)

    assert ledger.remove_with_revocation(entry_id("upload"), origin, digest) == [peer]
    assert ledger.entries() == []
    assert ledger.resolve_share(token) is None
    restored = ShareLedger(tmp_path, clock=Clock())
    assert restored._origin_revocations == ledger._origin_revocations
    assert restored.pending_revocations(peer)[0]["upload_id"] == "upload"
    assert restored.acknowledge_revocation(origin, "upload", digest, peer)
    assert restored.pending_revocations(peer) == []
    assert ShareLedger(tmp_path, clock=Clock())._origin_revocations == {}

    assert restored.accept_peer_revocation(origin, "upload", digest)
    assert restored.accept_peer_revocation(origin, "upload", digest)  # duplicate is idempotent
    assert restored.has_peer_revocation(origin, "upload", digest)
    assert not restored.has_peer_revocation(origin, "upload", "d" * 64)
    again = ShareLedger(tmp_path, clock=Clock())
    assert again.has_peer_revocation(origin, "upload", digest)

    monkeypatch.setattr(share_ledger_revocations, "MAX_REVOCATIONS", 1)
    assert again.accept_peer_revocation(origin, "second", digest) is False


def test_revocation_capacity_refuses_source_removal_before_mutation(ledger, monkeypatch):
    import share_ledger_revocations

    monkeypatch.setattr(share_ledger_revocations, "MAX_REVOCATIONS", 0)
    ledger.note_started("upload", "archive.tar", 10, storage_only=True, source_digest="c" * 64)
    ledger.note_complete("upload")
    peer = "b" * 32
    assert ledger.record_share_recipient("upload", peer)
    assert ledger.remove_with_revocation(entry_id("upload"), "a" * 32, "c" * 64) is None
    assert len(ledger.entries()) == 1


def test_late_peer_completion_cannot_resurrect_revoked_identity(ledger):
    origin, origin_upload, digest = "a" * 32, "source-upload", "c" * 64
    ledger.note_started("local-copy", "archive.tar", 10, storage_only=True,
                        source_digest=digest, origin_node_id=origin,
                        origin_upload_id=origin_upload)
    assert ledger.accept_peer_revocation(origin, origin_upload, digest)
    assert not ledger.note_peer_complete("local-copy", (1, 2, 3),
                                         origin_node_id=origin,
                                         origin_upload_id=origin_upload)
    row = ledger.entries()[0]
    assert row["state"] == "receiving" and row["peer_received"] is False


def test_not_local_share_keeps_only_identity_and_link_across_restart(ledger, tmp_path):
    digest = "a" * 64
    upload_id = ledger.note_not_local("large.bin", 987654321, digest, "Ann", "p1")
    token = ledger.share_token(upload_id)
    restored = ShareLedger(tmp_path, clock=Clock())
    entry = restored.entries()[0]
    assert entry["state"] == "not_local" and entry["size"] == 987654321
    assert entry["source_digest"] == digest and entry["storage_only"] is True
    assert restored.resolve_share(token) == upload_id
    assert not (tmp_path / f"{upload_id}.bin").exists()


def test_reselect_fulfills_same_not_local_entry_and_keeps_link(ledger):
    old_digest, new_digest = "a" * 64, "b" * 64
    placeholder = ledger.note_not_local("large.bin", 20, old_digest, "Ann", "p1")
    token = ledger.share_token(placeholder)
    public_id = entry_id(placeholder)
    assert ledger.fulfill_not_local(public_id, "verified-upload", "large.bin", 20,
                                    new_digest, "other") is None
    assert ledger.fulfill_not_local(public_id, "verified-upload", "large.bin", 20,
                                    new_digest, "p1") == placeholder
    row = ledger.entries()[0]
    assert (row["upload_id"], row["storage_upload_id"], row["state"],
            row["source_digest"]) == (placeholder, "verified-upload", "complete", new_digest)
    assert ledger.resolve_share(token) == placeholder


def test_reselect_that_still_does_not_fit_updates_original_placeholder(ledger):
    placeholder = ledger.note_not_local("old.bin", 10, "a" * 64, "Ann", "p1")
    token = ledger.share_token(placeholder)
    assert ledger.update_not_local(entry_id(placeholder), "new.tar", 15,
                                   "c" * 64, "p1") == placeholder
    row = ledger.entries()[0]
    assert (row["upload_id"], row["name"], row["size"], row["source_digest"], row["state"]) == (
        placeholder, "new.tar", 15, "c" * 64, "not_local")
    assert ledger.resolve_share(token) == placeholder


def test_wants_capped_keeping_most_recent(tmp_path, monkeypatch):
    monkeypatch.setattr(sl, "MAX_WANTS", 2)
    led = ShareLedger(tmp_path, clock=Clock())
    for i in range(4):
        led.want(f"k{i}", "n", "", "", "")
    assert sorted(led.wants()) == ["k2", "k3"]


def test_unreadable_file_is_quarantined_not_overwritten(tmp_path):
    _write(tmp_path, "{not json")
    led = ShareLedger(tmp_path)
    assert led.entries() == []
    assert (tmp_path / (sl.FILE_NAME + ".bad")).read_text() == "{not json"
    assert not (tmp_path / sl.FILE_NAME).exists()


@pytest.mark.parametrize("payload", [[], {"version": 2, "entries": [{}]}, {"entries": []}, "3"])
def test_wrong_shape_or_version_loads_empty(tmp_path, payload):
    _write(tmp_path, payload)
    led = ShareLedger(tmp_path)
    assert led.entries() == [] and led.wants() == {}


def test_load_drops_bad_rows_and_cleans_good_ones(tmp_path):
    good = {"upload_id": "ok", "name": "n\x00", "size": 3, "state": "complete",
            "started_at": -5, "updated_at": "x", "contributor": "C" * 99}
    rows = [good, "str", {"upload_id": "", "name": "n", "size": 1, "state": "complete"},
            {"upload_id": "u" * 129, "name": "n", "size": 1, "state": "complete"},
            {"upload_id": "a", "name": "", "size": 1, "state": "complete"},
            {"upload_id": "b", "name": "n", "size": True, "state": "complete"},
            {"upload_id": "c", "name": "n", "size": -1, "state": "complete"},
            {"upload_id": "d", "name": "n", "size": 1, "state": "bogus"}]
    _write(tmp_path, {"version": 1, "entries": rows,
                      "wants": {"k": {"name": "w", "at": -1}, "": {"name": "x"},
                                "bad": "str", "noname": {"name": ""}}})
    led = ShareLedger(tmp_path)
    (row,) = led.entries()
    assert row["name"] == "n" and row["started_at"] == 0.0 and row["updated_at"] == 0.0
    assert len(row["contributor"]) == sl.MAX_PERSON
    assert list(led.wants()) == ["k"] and led.wants()["k"]["at"] == 0.0


def test_load_tolerates_non_list_entries_and_non_dict_wants(tmp_path):
    _write(tmp_path, {"version": 1, "entries": None, "wants": [1]})
    led = ShareLedger(tmp_path)
    assert led.entries() == [] and led.wants() == {}


def test_save_failure_keeps_memory_and_does_not_raise(tmp_path, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(sl.store, "replace_bytes", fail)
    led = ShareLedger(tmp_path, clock=Clock())
    led.note_started("u", "n", 1)
    assert led.want("k", "n", "", "", "") is True
    assert len(led.entries()) == 1 and "k" in led.wants()
    assert not led.path.exists()
