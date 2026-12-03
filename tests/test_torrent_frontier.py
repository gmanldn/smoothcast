from __future__ import annotations

from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import torrent_frontier as tf  # noqa: E402

PIECE = 1000


def control(bits: str, total: int = 8000) -> tf.Control:
    padded = bits.ljust(-(-len(bits) // 8) * 8, "0")
    return tf.Control(PIECE, total, int(padded, 2).to_bytes(len(padded) // 8, "big"))


def blob(bitfield: bytes, total: int = 8000, hash_bytes: int = 20) -> bytes:
    return (struct.pack(">HII", 1, 1, hash_bytes) + b"\x01" * hash_bytes
            + struct.pack(">IQQI", PIECE, total, 0, len(bitfield)) + bitfield + struct.pack(">I", 0))


def test_parse_round_trip_and_rejects_garbage():
    got = tf.parse_control(blob(b"\xf0"))
    assert got == tf.Control(PIECE, 8000, b"\xf0")
    for bad in (b"", b"\x00" * 40, blob(b"\xf0")[:30], blob(b"")):
        assert tf.parse_control(bad) is None


def test_prefix_stops_at_the_first_missing_piece():
    assert tf.contiguous_prefix(control("11101111"), 0, 8000) == 3000
    assert tf.contiguous_prefix(control("00001111"), 0, 8000) == 0
    assert tf.contiguous_prefix(control("11111111"), 0, 8000) == 8000


def test_prefix_of_a_file_inside_the_torrent_starts_at_its_own_first_piece():
    ctl = control("01110000")  # file starts mid-piece 1
    assert tf.contiguous_prefix(ctl, 1500, 5000) == 4000 - 1500


def test_file_ends_before_the_last_piece_is_complete_only_to_its_own_end():
    assert tf.contiguous_prefix(control("11111111"), 0, 7500) == 7500


def test_tail_ready_needs_every_covering_piece():
    assert tf.tail_ready(control("10000001"), 0, 8000, 1000)
    assert not tf.tail_ready(control("10000001"), 0, 8000, 1500)
    assert not tf.tail_ready(control("11111110"), 0, 8000, 100)
    assert not tf.tail_ready(control("11111111"), 0, 0, 100)
