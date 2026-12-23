"""Granite 1: observe upload readiness and privacy independently of engine flags."""
from hashlib import sha256
from pathlib import PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from portal_upload_activity import room_queue_receipts, room_transfers, upload_summary


def item(**changes):
    return SimpleNamespace(**{
        "upload_id": "secret-resume-handle", "owner": "secret-owner", "client": "secret-client",
        "name": "film.mkv", "size": 100, "received": 100, "committed": 100,
        "complete_path": PurePosixPath("/private/film.mkv"), "media_catalogued": True,
        "keep_partial": False, "directory_synced": True, "storage_only": False,
        "receipt_saved": True, "cast_submitted": True, "cancelled": False,
        "early_cast": "idle", "dispatch_pending": False, "audio_only": False,
        "queue_only": True, "created_at": 10, "last_at": 20, "batch_index": 0,
        "batch_total": 0, **changes,
    })


def queue_key(path):
    return sha256(str(path).encode("utf-8", "surrogatepass")).hexdigest()[:12]


@pytest.mark.parametrize("path", [PurePosixPath("/private/film.mkv"),
                                  PureWindowsPath("C:/private/film.mkv")])
def test_receipt_requires_each_fact_and_exact_identity(path):
    key = queue_key(path)
    expected = {key: {"stage": "ready", "size": 100, "received": 100, "committed": 100,
                      "kind": "video", "source": "Upload → room"}}
    assert room_queue_receipts([item(complete_path=path)], {key}) == expected
    for changes in ({"complete_path": None}, {"cancelled": True}, {"cast_submitted": False},
                    {"receipt_saved": False}, {"media_catalogued": False},
                    {"directory_synced": False}, {"committed": 99}, {"committed": 101}):
        assert room_queue_receipts([item(**{"complete_path": path, **changes})],
                                   {key, queue_key(None)}) == {}
    assert room_queue_receipts([item(complete_path=path)], {"unrelated"}) == {}
    assert room_queue_receipts([item(complete_path=path)], set()) == {}


def test_receipt_reports_observed_received_not_declared_size():
    path = PurePosixPath("/private/film.mkv")
    key = queue_key(path)
    # committed claims full size but fewer bytes were observed: no receipt.
    assert room_queue_receipts([item(complete_path=path, received=99)], {key}) == {}
    row = room_queue_receipts([item(complete_path=path)], {key})[key]
    assert row["received"] == 100


@pytest.mark.parametrize("changes", [{"received": 99}, {"committed": 99},
                                     {"complete_path": None}, {"media_catalogued": False},
                                     {"directory_synced": False}, {"receipt_saved": False}])
def test_storage_completion_requires_every_durable_fact(changes):
    pending = upload_summary(item(storage_only=True, **changes), 20)
    assert pending["complete"] is False
    assert pending["phase"] != "complete"
    assert upload_summary(item(storage_only=True), 20)["complete"] is True


def test_pending_receipt_outlives_ttl_without_leaking_private_identity():
    pending = item(receipt_saved=False, received=99)
    rows = room_transfers([pending], {}, 500, 10)
    assert len(rows) == 1
    row = rows[0]
    assert row["stage"] == "receipt_pending"
    assert row["received"] == row["committed"] == 99
    assert row["id"] != pending.upload_id
    assert all(secret not in repr(row) for secret in (pending.upload_id, pending.owner,
                                                     pending.client, str(pending.complete_path)))
    assert room_transfers([item(receipt_saved=True)], {}, 500, 10) == []
    assert room_transfers([item(storage_only=True, receipt_saved=False)], {}, 500, 10) == []
    assert room_transfers([item(cancelled=True, receipt_saved=False)], {}, 500, 10) == []
    assert room_transfers([item(cast_submitted=False, receipt_saved=False)], {}, 500, 10) == []


def test_summary_never_reports_more_durable_bytes_than_received():
    summary = upload_summary(item(received=99, committed=100), 20)
    assert summary["committed"] == summary["received"] == 99
    assert summary["complete"] is False


@pytest.mark.parametrize("changes", [{"directory_synced": False}, {"media_catalogued": False}])
def test_room_row_not_awaiting_acceptance_before_durable_facts(changes):
    base = {"receipt_saved": False, "cast_submitted": False}
    rows = room_transfers([item(**base, **changes)], {}, 20, 10)
    assert [r["stage"] for r in rows] == ["verifying"]
    rows = room_transfers([item(**base)], {}, 20, 10)
    assert [r["stage"] for r in rows] == ["awaiting_acceptance"]
