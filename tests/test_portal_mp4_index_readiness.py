"""Progressive-cast readiness: the MP4 front-index scan is bounded and honest (Refs #572)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_upload_mp4  # noqa: E402
import portal_uploads  # noqa: E402


def _box(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


FTYP = _box(b"ftyp", b"isom0000")
MOOV = _box(b"moov", b"x" * 64)
MDAT = _box(b"mdat", b"y" * 128)


def test_faststart_is_castable_and_mdat_first_is_not(tmp_path):
    fast = tmp_path / "fast.mp4"
    fast.write_bytes(FTYP + MOOV + MDAT)
    slow = tmp_path / "slow.mp4"
    slow.write_bytes(FTYP + MDAT + MOOV)
    assert portal_uploads.is_progressively_castable("fast.mp4", fast)
    assert not portal_uploads.is_progressively_castable("slow.mp4", slow)


def test_partial_moov_waits_then_becomes_ready(tmp_path):
    path = tmp_path / "late.mp4"
    data = FTYP + MOOV + MDAT
    cursor = portal_uploads._Mp4IndexCursor()
    path.write_bytes(data[: len(FTYP) + 10])
    assert portal_uploads._mp4_index_state(path, cursor) is None
    path.write_bytes(data[: len(FTYP) + len(MOOV) - 1])
    assert portal_uploads._mp4_index_state(path, cursor) is None
    path.write_bytes(data)
    assert portal_uploads._mp4_index_state(path, cursor) is True


def test_truncated_partial_resets_cached_boundaries(tmp_path):
    path = tmp_path / "trunc.mp4"
    path.write_bytes(FTYP + MOOV)
    cursor = portal_uploads._Mp4IndexCursor()
    assert portal_uploads._mp4_index_state(path, cursor) is True
    path.write_bytes(FTYP + MDAT)
    assert portal_uploads._mp4_index_state(path, cursor) is False


def test_oversized_or_corrupt_box_is_nonprogressive(tmp_path):
    path = tmp_path / "bad.mp4"
    path.write_bytes(FTYP + (4).to_bytes(4, "big") + b"free")  # size < header
    assert portal_uploads._mp4_index_state(path) is False
    huge = tmp_path / "huge.mp4"
    huge.write_bytes(FTYP + (portal_upload_mp4._MP4_SCAN_LIMIT + 1).to_bytes(4, "big") + b"free")
    assert portal_uploads._mp4_index_state(huge) is False
