from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mp4_index as mi  # noqa: E402

TAIL = [("ftyp", 0, 32), ("mdat", 32, 9000), ("moov", 9032, 968)]
FAST = [("ftyp", 0, 32), ("moov", 32, 968), ("mdat", 1000, 9000)]


def test_index_at_end_needs_a_tail_fetch():
    got = mi.plan(TAIL, 10000)
    assert got.kind == "tail" and got.needs_tail_fetch and (got.moov_offset, got.moov_size) == (9032, 968)


def test_faststart_needs_no_tail_fetch():
    got = mi.plan(FAST, 10000)
    assert got.kind == "faststart" and not got.needs_tail_fetch and got.mdat_offset == 1000


def test_anything_that_does_not_tile_the_file_is_unusable():
    bad = [
        TAIL[:2], [("ftyp", 0, 32), ("mdat", 40, 8960), ("moov", 9000, 1000)],      # gap
        [("ftyp", 0, 32), ("mdat", 32, 9500), ("moov", 9032, 968)],                 # overlap/overrun
        TAIL + [("moov", 10000, 8)], [("ftyp", 0, 32), ("moov", 32, 968), ("moov", 1000, 9000)],
        [("ftyp", 0, 32), ("mdat", 32, 9968), ("moov", 10000, 0)], [("abcd", 0, 10000)],
        [("ftyp", 0, 32), ("mdat", 32, 9000), ("moov", 9032, 968), ("free", 10000, 8)],
        "not a list", [], [["ftyp", 0]], [("ftyp", "0", 32)],
    ]
    for boxes in bad:
        assert mi.plan(boxes, 10000) is mi.UNUSABLE, boxes


def test_oversized_moov_or_bad_file_size_is_rejected():
    big = [("ftyp", 0, 32), ("mdat", 32, 100), ("moov", 132, mi.MAX_MOOV_BYTES + 1)]
    assert mi.plan(big, 132 + mi.MAX_MOOV_BYTES + 1) is mi.UNUSABLE
    assert mi.plan(TAIL, 0) is mi.UNUSABLE and mi.plan(TAIL, True) is mi.UNUSABLE
