"""Failure-focused contracts for the upload display boundary (no I/O)."""
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

import portal_upload_activity as projection


def upload(**fields):
    return SimpleNamespace(**{
        "upload_id": "private-resume-handle", "owner": "private-owner",
        "name": "clip.mp4", "client": "private-client", "size": 100,
        "created_at": 10.0, "last_at": 20.0, "received": 100,
        "committed": 100, "complete_path": Path("/private/clip.mp4"),
        "media_catalogued": True, "keep_partial": False,
        "directory_synced": True, "storage_only": False,
        "receipt_saved": True, "cast_submitted": True,
        "cancelled": False, "early_cast": "idle", "dispatch_pending": False,
        "audio_only": False, "queue_only": True, "batch_index": 0,
        "batch_total": 0, **fields,
    })


@pytest.mark.parametrize("path_type", [Path, PurePosixPath, PureWindowsPath])
@pytest.mark.parametrize("fields", [
    {"complete_path": None}, {"cancelled": True}, {"cast_submitted": False},
    {"receipt_saved": False}, {"media_catalogued": False},
    {"directory_synced": False}, {"committed": 99},
])
def test_queue_receipts_require_every_durable_fact(fields, path_type):
    from queue_metadata import portal_queue_id
    path = path_type("/private/clip.mp4")
    key = portal_queue_id(str(path))
    assert projection.room_queue_receipts([upload(**{"complete_path": path, **fields})], {key}) == {}
    result = projection.room_queue_receipts([upload(complete_path=path)], {key})
    assert result == {key: {"stage": "ready", "size": 100, "received": 100,
                            "committed": 100, "kind": "video", "source": "Upload → room"}}
    assert projection.room_queue_receipts([upload(complete_path=path)], {"wrong"}) == {}


def test_storage_only_cannot_report_success_until_receipt_and_stays_private():
    item = upload(storage_only=True, receipt_saved=False, cast_submitted=False)
    assert projection.upload_summary(item, 20)["phase"] == "finalizing"
    assert not projection.upload_summary(item, 20)["complete"]
    assert projection.room_transfers([item], {}, 20, 100) == []
    item.receipt_saved = True
    assert projection.upload_summary(item, 20)["complete"]
    assert projection.room_transfers([item], {}, 20, 100) == []


def test_pending_receipt_survives_ttl_and_projection_hides_private_fields():
    item = upload(receipt_saved=False, received=99)
    rows = projection.room_transfers([item], {}, 500, 1)
    assert len(rows) == 1
    row = rows[0]
    assert row["stage"] == "receipt_pending" and row["committed"] == 99
    assert row["id"] == projection._room_transfer_id(item.upload_id)
    assert not any(secret in repr(row) for secret in
                   (item.upload_id, item.owner, item.client, str(item.complete_path)))


def test_announced_rows_expire_and_room_projection_is_bounded():
    waiting = {"name": "waiting.mp4", "size": 12, "audio": False, "queue": True}
    expired = {"expired-owner": (19, [waiting]), "current-owner": (21, [waiting] * 50)}
    rows = projection.room_transfers([], expired, 20, 100)
    assert len(rows) == 24 and all(row["stage"] == "waiting" for row in rows)
    assert len({row["id"] for row in rows}) == 24
    assert "expired-owner" not in expired and "current-owner" in expired


@pytest.mark.parametrize("received,committed", [(0, 100), (50, 100), (100, 50), (100, 100)])
def test_upload_summary_reports_consistent_offsets_and_completion(received, committed):
    item = upload(received=received, committed=committed)
    summary = projection.upload_summary(item, 20)
    assert summary["received"] == received
    assert summary["committed"] == min(received, committed)
    assert summary["percent"] == received
    assert summary["bytes_per_second"] == received // 10
    assert summary["complete"] == (received == committed == 100)


@pytest.mark.parametrize("keep_partial,storage_only,receipt_saved,directory_synced,complete", [
    (False, False, False, True, True),
    (True, False, False, False, False),
    (True, False, False, True, True),
    (False, True, False, True, False),
    (False, True, True, False, False),
    (False, True, True, True, True),
])
def test_upload_summary_requires_directory_sync_even_for_progressive_sources(
        keep_partial, storage_only, receipt_saved, directory_synced, complete):
    item = upload(keep_partial=keep_partial, storage_only=storage_only,
                  receipt_saved=receipt_saved, directory_synced=directory_synced)
    summary = projection.upload_summary(item, 20)
    assert summary["complete"] == complete
    assert summary["phase"] == ("complete" if complete else "finalizing")
