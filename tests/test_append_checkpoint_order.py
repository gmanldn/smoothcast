"""A published checkpoint must never reference bytes removed by failed append."""
import json
from io import BytesIO

import pytest

import portal_uploads as pu


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "CHECKPOINT_BYTES", 3)
    first = pu.UploadManager(tmp_path, clock=lambda: 1.0)
    try:
        yield first
    finally:
        first.close()


def prepare(manager):
    uid = manager.create("owner", "film.mkv", 9, queue_only=True)["id"]
    manager.append("owner", uid, "bytes 0-2/9", 3, BytesIO(b"abc"))
    return uid, manager.root / f"{uid}.partial", manager.root / f"{uid}.upload.json"


@pytest.mark.parametrize("after_publish", [False, True])
def test_uncertain_checkpoint_retains_bytes_until_old_checkpoint_is_durable(
        manager, monkeypatch, after_publish):
    uid, partial, sidecar = prepare(manager)
    write = manager._write_metadata
    sync = manager._sync_directory

    def fail(*args):
        raise OSError("checkpoint unavailable")

    if after_publish:
        monkeypatch.setattr(manager, "_sync_directory", fail)
    else:
        monkeypatch.setattr(manager, "_write_metadata", fail)
    with pytest.raises(OSError, match="checkpoint unavailable"):
        manager.append("owner", uid, "bytes 3-5/9", 3, BytesIO(b"def"))
    status = manager.status("owner", uid)
    assert (status["received"], status["committed"]) == (3, 3)
    assert json.loads(sidecar.read_text())["committed"] == (6 if after_publish else 3)
    assert partial.read_bytes() == b"abcdef"

    # An unsuccessful repair must not read or overwrite the retry body.
    monkeypatch.setattr(manager, "_sync_directory", sync)
    monkeypatch.setattr(manager, "_write_metadata", fail)
    retry = BytesIO(b"DEF")
    with pytest.raises(OSError, match="checkpoint unavailable"):
        manager.append("owner", uid, "bytes 3-5/9", 3, retry)
    assert retry.tell() == 0
    assert partial.read_bytes() == b"abcdef"
    assert manager.status("owner", uid)["received"] == 3

    monkeypatch.setattr(manager, "_write_metadata", write)
    result = manager.append("owner", uid, "bytes 3-5/9", 3, BytesIO(b"DEF"))
    assert (result["received"], result["committed"]) == (6, 6)
    assert partial.read_bytes() == b"abcDEF"
    assert json.loads(sidecar.read_text())["committed"] == 6


def test_short_retry_rolls_back_only_after_checkpoint_repair(manager, monkeypatch):
    uid, partial, sidecar = prepare(manager)
    sync = manager._sync_directory

    def fail():
        raise OSError("directory sync unavailable")

    monkeypatch.setattr(manager, "_sync_directory", fail)
    with pytest.raises(OSError):
        manager.append("owner", uid, "bytes 3-5/9", 3, BytesIO(b"def"))
    monkeypatch.setattr(manager, "_sync_directory", sync)
    with pytest.raises(pu.UploadError):
        manager.append("owner", uid, "bytes 3-5/9", 3, BytesIO(b"D"))
    assert partial.read_bytes() == b"abc"
    assert json.loads(sidecar.read_text())["committed"] == 3
    status = manager.status("owner", uid)
    assert (status["received"], status["committed"]) == (3, 3)


def test_restart_recovers_published_checkpoint_without_missing_bytes(manager, monkeypatch):
    uid, partial, sidecar = prepare(manager)

    def fail():
        raise OSError("directory sync unavailable")

    monkeypatch.setattr(manager, "_sync_directory", fail)
    with pytest.raises(OSError):
        manager.append("owner", uid, "bytes 3-5/9", 3, BytesIO(b"def"))
    manager.close()
    recovered = pu.UploadManager(manager.root, clock=lambda: 2.0)
    try:
        status = recovered.status("owner", uid)
        assert (status["received"], status["committed"]) == (6, 6)
        assert partial.read_bytes() == b"abcdef"
        assert json.loads(sidecar.read_text())["committed"] == 6
        assert recovered.append("owner", uid, "bytes 6-8/9", 3, BytesIO(b"ghi"))["received"] == 9
        assert partial.read_bytes() == b"abcdefghi"
    finally:
        recovered.close()
