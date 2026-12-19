"""Tail-index MP4 layout detection for browser-assisted progressive casting (#7784)."""
from __future__ import annotations

from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_upload_mp4 as mp4


def _box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _layout(tmp_path, data: bytes):
    path = tmp_path / "f.mp4"
    path.write_bytes(data)
    return mp4._mp4_tail_index_layout(path)


def test_mdat_before_moov_reports_offset_and_size(tmp_path):
    ftyp = _box(b"ftyp", b"isom0000")
    mdat = _box(b"mdat", b"x" * 100)
    assert _layout(tmp_path, ftyp + mdat + _box(b"moov")) == (len(ftyp), len(mdat))


def test_front_index_is_not_a_tail_layout(tmp_path):
    assert _layout(tmp_path, _box(b"ftyp") + _box(b"moov") + _box(b"mdat", b"x" * 9)) is None


def test_64bit_mdat_size_is_read(tmp_path):
    ftyp = _box(b"ftyp")
    big = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + 40) + b"x" * 40
    assert _layout(tmp_path, ftyp + big) == (len(ftyp), 56)


def test_malformed_or_truncated_headers_are_not_usable(tmp_path):
    assert _layout(tmp_path, b"") is None
    assert _layout(tmp_path, b"\x00\x00\x00") is None
    assert _layout(tmp_path, struct.pack(">I", 4) + b"mdat") is None  # size below header
    assert _layout(tmp_path, struct.pack(">I", 1) + b"mdat" + b"\x00" * 3) is None  # cut extended size


def test_box_past_scan_limit_is_not_usable(tmp_path):
    huge = struct.pack(">I", 1) + b"free" + struct.pack(">Q", mp4._MP4_SCAN_LIMIT + 1)
    assert _layout(tmp_path, huge) is None


def test_missing_file_is_not_usable(tmp_path):
    assert mp4._mp4_tail_index_layout(tmp_path / "absent.mp4") is None
