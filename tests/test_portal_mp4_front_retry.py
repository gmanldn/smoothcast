"""Front-index admission remains valid across progressive upload retries (#7784)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_upload_mp4 as mp4


def _box(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


@pytest.mark.parametrize("extended", [False, True])
def test_completed_pending_front_index_survives_retry(tmp_path, extended):
    path = tmp_path / "retry.mp4"
    prefix = _box(b"ftyp", b"isom0000")
    payload = b"x" * 64
    moov = ((1).to_bytes(4, "big") + b"moov" + (16 + len(payload)).to_bytes(8, "big") + payload
            if extended else _box(b"moov", payload))
    data = prefix + moov + _box(b"mdat", b"y" * 128)
    cursor = mp4._Mp4IndexCursor()
    path.write_bytes(prefix + moov[:-1])
    assert mp4._mp4_index_state(path, cursor) is None
    path.write_bytes(prefix + moov)
    assert mp4._mp4_index_state(path, cursor) is True
    # Retry after another append: do not mistake the following mdat for a tail index.
    path.write_bytes(data[:-64])
    assert mp4._mp4_index_state(path, cursor) is True
    assert mp4._mp4_index_state(path, cursor) is True
    # Rollback must invalidate the old verified boundary.
    path.write_bytes(prefix + moov[:-1])
    assert mp4._mp4_index_state(path, cursor) is None
    path.write_bytes(prefix)
    assert mp4._mp4_index_state(path, cursor) is None
    path.write_bytes(prefix + _box(b"mdat", b"z" * 128))
    assert mp4._mp4_index_state(path, cursor) is False


def test_tail_index_remains_nonprogressive(tmp_path):
    path = tmp_path / "tail.mp4"
    path.write_bytes(_box(b"ftyp") + _box(b"mdat", b"x" * 64) + _box(b"moov"))
    cursor = mp4._Mp4IndexCursor()
    assert mp4._mp4_index_state(path, cursor) is False
    assert mp4._mp4_index_state(path, cursor) is False
